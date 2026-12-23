"""Patch notes after a deploy (announce.py) through the real eventer-mcp: everyone in an
event gets them once, in their language; hosts get the hosts' part; /whatsnew repeats them."""

import json

import pytest
from pytest_check import check
from sqlalchemy import Engine
from sqlmodel import Session, select

from eventer_agent.announce import Announcer
from eventer_agent.db import ReleaseSent
from eventer_agent.gateway.admin import AdminClient
from eventer_agent.gateway.mcp_client import McpGateway
from eventer_agent.releases import Release, last_notes, notes
from eventer_agent.reminders import NOTED
from tests.integration.test_join import (
    DANA,
    OWNER,
    STRANGER,
    _desk,
    _owner_and_dana,
    _sign_up,
    _visitor,
)
from tests.integration.test_reminders import Outbox, Telegram

pytestmark = pytest.mark.anyio

QUIET = Release(version="9.9.9", notify=False, everyone={}, hosts={})


def _announcer(agent_db: Engine, desk: object, gateway: McpGateway, **options: object) -> Announcer:
    return Announcer(
        agent_db,
        desk.accounts,  # type: ignore[attr-defined]
        gateway,
        desk.history,  # type: ignore[attr-defined]
        owner_id=OWNER,
        **options,  # type: ignore[arg-type]
    )


async def test_everyone_in_an_event_gets_the_notes_once_in_their_language(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - George hosts; Dana (writes Hebrew) is a guest
    desk = _desk(agent_db, admin, gateway)
    await _owner_and_dana(desk, gateway)
    announcer, outbox = _announcer(agent_db, desk, gateway), Outbox()

    # Act - twice, like the 10:00 and 10:05 runs (or a deploy's two instances)
    first = await announcer.run(outbox)
    second = await announcer.run(outbox)

    # Assert
    release = last_notes()
    with check:
        assert sorted(outbox.sent) == sorted(
            [
                (OWNER, notes(release, "en", host=True)),
                (DANA, notes(release, "he", host=False)),
            ]
        )
    with check:
        assert (first.sent, second.sent, second.already) == (2, 0, 2)


async def test_someone_in_no_event_gets_nothing(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - the owner signed up but has no event
    desk = _desk(agent_db, admin, gateway)
    await _sign_up(desk, OWNER, "George")
    outbox = Outbox()

    # Act
    result = await _announcer(agent_db, desk, gateway).run(outbox)

    # Assert
    assert (result.sent, outbox.sent) == (0, [])


async def test_a_quiet_release_sends_nothing(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)
    await _owner_and_dana(desk, gateway)
    outbox = Outbox()

    await _announcer(agent_db, desk, gateway, release=QUIET).run(outbox)

    assert outbox.sent == []


async def test_a_refused_send_is_tried_again(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    from telegram.error import BadRequest

    desk = _desk(agent_db, admin, gateway)
    await _owner_and_dana(desk, gateway)
    announcer = _announcer(agent_db, desk, gateway)
    telegram = Telegram(BadRequest("Message is too long"))

    first = await announcer.run(telegram)
    second = await announcer.run(telegram)

    assert (first.failed, second.sent, len(telegram.sent)) == (1, 1, 2)


async def test_the_notes_go_into_the_history(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)
    await _owner_and_dana(desk, gateway)

    await _announcer(agent_db, desk, gateway).run(Outbox())

    history = await desk.history.messages(DANA)
    assert NOTED in json.dumps(history[-2]["content"], ensure_ascii=False)


async def test_forget_deletes_their_notes_row(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)
    await _owner_and_dana(desk, gateway)
    await _announcer(agent_db, desk, gateway).run(Outbox())

    await desk.accounts.forget(DANA)

    with Session(agent_db) as session:
        users = {row.telegram_user_id for row in session.exec(select(ReleaseSent)).all()}
    assert users == {OWNER}


async def test_whatsnew_shows_the_notes_with_the_hosts_part_for_a_host(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway)
    await _owner_and_dana(desk, gateway)

    # Act
    host = await desk.front.on_whatsnew(_visitor(OWNER, "George"))
    guest = await desk.front.on_whatsnew(_visitor(DANA))
    stranger = await desk.front.on_whatsnew(_visitor(STRANGER))

    # Assert
    release = last_notes()
    with check:
        assert (host.text, host.html) == (notes(release, "en", host=True), True)
    with check:
        assert guest.text == notes(release, "en", host=False)
    with check:
        assert stranger.text == notes(release, "en", host=False)
