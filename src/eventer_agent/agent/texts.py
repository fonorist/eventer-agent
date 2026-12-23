"""The bot's own fixed messages (errors, "already done", "not open yet") in the person's
language. Claude answers in whatever language the person writes; these messages don't go
through Claude, so the bot picks the language itself (`lang_of`): from the letters of the
message when it can tell (that's the language Claude answers in), else from the Telegram
app's language. The app language alone isn't enough: many Russian speakers in Israel run
Telegram in Hebrew or English, and a Russian answer with a Hebrew note would be odd.

Guests write Hebrew, Russian or English. Anything else gets English.
Hebrew uses plural verbs ("נסו") so a message doesn't have to guess the reader's gender.
"""

from dataclasses import dataclass
from typing import Literal

Lang = Literal["en", "he", "ru"]


def _script_of(text: str) -> Lang | None:
    """The language of the text's letters, or None (emoji, digits, empty).

    Hebrew and Russian messages are full of Latin words (Coca-Cola, links), but English
    messages almost never contain Hebrew or Cyrillic letters. So any Hebrew or Cyrillic
    letter means he or ru (whichever has more); English only when there are neither."""
    hebrew = sum("\u0590" <= char <= "\u05ff" for char in text)
    cyrillic = sum("\u0400" <= char <= "\u04ff" for char in text)
    if hebrew or cyrillic:
        return "he" if hebrew >= cyrillic else "ru"
    if any(char.isascii() and char.isalpha() for char in text):
        return "en"
    return None


def lang_of(language_code: str | None, text: str | None = None) -> Lang:
    """The language for the bot's own messages: the script of `text` if it has letters,
    else Telegram's IETF app language ("he", "ru", "en-US"...), else English."""
    if text and (by_letters := _script_of(text)):
        return by_letters
    code = (language_code or "").lower().split("-")[0]
    if code in ("he", "iw"):  # "iw" = the old code for Hebrew, still sent by some clients
        return "he"
    if code == "ru":
        return "ru"
    return "en"


@dataclass(frozen=True)
class Texts:
    not_open: str  # {user_id}
    ai_trouble: str
    planner_trouble: str
    too_slow: str
    our_bug: str
    already_done: str  # {done}
    maybe_done: str  # {doing}
    empty: str  # Claude gave no text at all
    reset_done: str
    # Joining (front.py)
    ask_name: str  # first contact: which name the others see + what happens to messages
    name_again: str  # that didn't work as a name; {max} characters
    confirm_name: str  # {name}: a typed name, before it's saved for good
    name_yes: str
    name_change: str
    old_button: str  # a "Yes" / "Change" under an older question
    ask_name_short: str  # after "Change"
    joined: str  # {name}, {title}: the first party - explains the bot
    joined_more: str  # {name}, {title}: another party, for someone who knows the bot
    bad_invite: str
    invite_removed: str  # the host removed them from that event
    invite_too_many: str  # too many wrong codes: wait
    already_joined: str  # {title}
    welcome_owner: str  # {name}: signed up without an invite, to create an event
    hello: str  # {name}: /start again, already has an account
    help: str
    forget_ask: str
    forget_button: str
    forget_expired: str  # an old "Yes, delete" button
    # Confirm buttons (B4): an action waits for the person's tap
    action_confirm: str
    action_cancel: str
    action_done: str
    action_cancelled: str
    action_failed: str  # {reason}: the server's own words
    action_expired: str  # an old, used or replaced Confirm button
    action_lost: str  # the button couldn't be stored
    action_replaced: str  # an earlier live Confirm button stopped working
    action_maybe_line: str  # {line}: the call that broke off
    action_not_run_line: str  # {line}: a call after it, not run
    # Messages the bot sends on its own to the people an action involves (notices.py)
    notice_paid_you: str  # {who} {amount}
    notice_you_paid: str  # {who} {amount}
    notice_share: str  # {who} {what} {amount} {share}
    notice_share_changed: str  # {who} {what} {amount} {share}
    notice_expense_changed: str  # {who} {what} {amount}: the payer, without a share
    notice_santa: str
    notice_joined: str  # {who} {title}: to the host
    forgotten: str
    busy: str  # a third message while one is answered and one waits (bot/updates.py)
    daily_limit: str  # {limit}: today's messages used up (usage.py); Claude isn't asked
    text_only: str  # a voice message, photo, sticker... in a private chat
    # The command menu (Telegram's "Menu" button), set at startup
    cmd_start: str
    cmd_help: str
    cmd_reset: str
    cmd_forget: str
    cmd_whatsnew: str  # the newest patch notes again (releases.py)
    cmd_spotify: str  # only in the host's menu (S1)
    # Under a reply with an invite link: Telegram's share page (pick a chat, it's sent)
    share_invite: str
    share_invite_text: str  # sent along with the link
    # The menu buttons under the input field in a private chat (bot/handlers.py): only
    # buttons that are complete by themselves (a tap always SENDS its text - Telegram can't
    # put it into the input field). Short, so a label never wraps under its emoji. The
    # first four go to Claude as typed text; "help" is answered at once.
    # Changing a label: Telegram keeps each person's OLD keyboard until it's replaced, so
    # keep the old label in MENU_LABELS / LOCAL_BUTTONS until everyone has the new one
    # (/start) - else an old label goes to Claude as plain text (works, costs a message).
    menu_list: str
    menu_money: str
    menu_santa: str
    menu_guests: str
    menu_music: str
    menu_help: str
    menu_placeholder: str  # grey hint in the empty input field, at most 64 characters
    # In the ☰ Menu of the owner and of anyone hosting an event (B4g): /newevent, /invite
    cmd_new_event: str
    cmd_invite: str
    # 🎉 New event (hosting/new_event.py): asked step by step, every step but the date
    # can be skipped
    ev_ask_title: str
    ev_presets: tuple[str, str, str]  # quick titles
    ev_default_title: str  # when the title is skipped
    ev_ask_date: str
    ev_weekdays: tuple[str, str, str, str, str, str, str]  # short, Monday first
    ev_ask_time: str
    ev_ask_place: str
    ev_at_home: str
    ev_ask_budget: str
    # The grey example in the input field for each step (at most 64 characters)
    ev_hint_title: str
    ev_hint_date: str
    ev_hint_time: str
    ev_hint_place: str
    ev_hint_budget: str
    ev_skip: str
    ev_cancel: str
    ev_create: str
    ev_confirm: str  # {summary}
    ev_created: str  # {title}
    ev_cancelled: str
    ev_maybe_created: str  # Create got no answer: the event MAY exist (never "try again")
    ev_nothing_open: str  # a step's button after the draft ended
    ev_old_question: str
    ev_use_buttons: str
    ev_bad_date: str
    ev_past_date: str
    ev_bad_time: str
    ev_bad_budget: str
    ev_too_long: str  # {max}
    ev_starts_at: str  # {time}: goes into the event's notes
    # 🔗 Invite
    inv_none: str
    inv_pick: str
    inv_ready: str  # {title} {link}
    # 💰 (hosting/money.py): written by the bot from eventer-mcp's numbers, never retold
    money_no_events: str
    money_no_expenses: str
    money_expenses: str
    money_total: str  # {amount}
    money_paid: str
    money_who_pays: str
    money_even: str
    # B9 daily reminders (reminders.py), sent by the bot on its own at 10:00
    rem_tomorrow: str  # {title}
    rem_where: str  # {place}
    rem_notes: str  # {notes}
    rem_bringing: str  # {items}
    rem_nothing_yet: str
    rem_open: str  # {items} {first}
    rem_all_taken: str
    rem_add_expenses: str  # {title}: after the event - write down what you paid
    rem_after: str  # {title}
    rem_you_pay: str  # {name} {amount}
    rem_pays_you: str  # {name} {amount}
    rem_even: str
    rem_after_more: str
    rem_digest_days: str  # {title} {days}
    rem_unclaimed: str  # {items}
    rem_silent: str  # {names}
    rem_all_set: str
    # Lines in words, never an arrow: in Hebrew text "דנה → ג'ורג'" shows the other way
    # round (an arrow isn't mirrored), and the direction is the whole point (review)
    money_expense_line: str  # {what} {amount} {who}
    money_paid_line: str  # {payer} {payee} {amount}: already paid back
    money_transfer_line: str  # {payer} {payee} {amount}: still to pay
    # /spotify (S1): only the host, once - connects his Spotify for the party playlists
    spotify_connect: str
    spotify_button: str
    spotify_only_host: str
    spotify_not_set_up: str
    spotify_connect_local: str  # the dev bot: pasting the address is the fallback
    spotify_connected: str
    spotify_already: str
    spotify_no_party: str
    spotify_no_account: str
    spotify_not_connected: str
    # The bot's profile, set at startup (bot/application.py)
    about: str  # the short text on the bot's profile, at most 120 characters
    description: str  # what people see before they press Start, at most 512 characters


EN = Texts(
    not_open=(
        "Hi! To use me, open the invite link from the party's host. "
        "(Your Telegram id is {user_id}.)"
    ),
    ai_trouble=(
        "Sorry, I can't think right now (the AI service had a problem). Try again in a minute."
    ),
    planner_trouble=(
        "Sorry, I can't reach the event planner right now (it may be waking up). "
        "Try again in a minute."
    ),
    too_slow="Sorry, that took too long and I stopped. Try again in a minute.",
    our_bug="Sorry, something went wrong on my side. Try again, or say it differently.",
    already_done=(
        "Before that, I had already done this: {done}. "
        "Please check before asking again, so nothing is done twice."
    ),
    maybe_done=(
        "I was in the middle of this when it stopped, so it may have happened: {doing}. "
        "Please check before asking again."
    ),
    empty="Sorry, I have no answer for that. Could you say it differently?",
    reset_done="Done - starting our chat fresh. Your events, list and money stay as they were.",
    ask_name=(
        "Hi! I'm EventerBot, I help plan the party. First: what name should the others see? "
        "Just the name - tap the button to use your Telegram name, or type another one.\n\n"
        "Good to know: I send your messages to Claude (Anthropic's AI) to answer them, and "
        "keep them until Jan 31. /forget deletes yours."
    ),
    name_again=(
        "Just the name please (up to {max} characters, e.g. Dana). Or tap the button to use "
        "your Telegram name."
    ),
    confirm_name='The others will see you as "{name}". Is that right?',
    name_yes="Yes",
    name_change="Change",
    old_button="That button is from an older question - please use the newest one.",
    ask_name_short="OK - what name should the others see?",
    joined=(
        "Welcome to {title}, {name}! 🎉\n"
        "I'm the party's helper. Write to me like to a friend, for example:\n"
        "• I'll bring 2 bottles of wine\n"
        "• add chips to the list\n"
        "• pizza 200, split with everyone\n"
        "The buttons below show the list, debts, your Santa and the guests. Money, Santa and "
        "deleting things wait for your tap on ✅ Confirm.\n\n"
        "First: is there anything you don't eat or drink?"
    ),
    joined_more="Welcome to {title}, {name}! 🎉 Is there anything you don't eat or drink?",
    bad_invite=(
        "That invite link didn't work (the code is wrong, expired or used up). "
        "Ask the host for a new one."
    ),
    invite_removed="The host removed you from this event, so you can't join it again.",
    invite_too_many=(
        "Too many invite codes that didn't work. Please wait a while (up to an hour), "
        "then open the link from the host again."
    ),
    already_joined="You're already in {title}. Just write to me!",
    welcome_owner=(
        "Welcome, {name}! To create an event, tell me its title, date and place, e.g. "
        '"New Year party on Dec 31 at my place".'
    ),
    hello="Hi {name}! Just write to me in plain words. /help shows what I can do.",
    help=(
        "I'm EventerBot - I help plan the party. Just write to me in plain words, in "
        "English, Hebrew or Russian.\n\n"
        "🛒 Shopping list\n"
        "• what should I bring?\n"
        "• I'll bring 2 bottles of wine\n"
        "• add chips and cola to the list\n"
        "• I bought the cola\n\n"
        "💰 Money\n"
        "• pizza 200, split with everyone\n"
        "• I paid Dana 50\n"
        "• who owes whom?\n\n"
        "🎅 Secret Santa\n"
        "• who is my Santa target?\n"
        "• my wishlist: books, socks\n"
        "• I'm not taking part\n\n"
        "🎵 Music (once the host has connected Spotify)\n"
        "• add Despacito - or send a link to a song\n"
        "• remove my last song\n\n"
        "The buttons under the chat ask the same in one tap: 🛒 the list, 💰 who pays whom, "
        "🎅 your Santa target, 👥 the guests, 🎵 the playlist.\n\n"
        "Money, Santa changes and deleting things wait for your tap on ✅ Confirm.\n\n"
        "Want a friend to join? Ask the host for an invite link - they can send it with the "
        "📤 Share button.\n"
        "Hosts (in the ☰ Menu): /newevent asks what, when and where step by step; /invite "
        'makes a link to share. Or write: "start Secret Santa". /spotify for the party '
        "playlist.\n\n"
        "/start - bring the buttons back\n"
        "/reset - start our chat fresh if I get confused (your events, list and money stay)\n"
        "/whatsnew - what's new in the bot\n"
        "/forget - delete your account and messages here\n\n"
        "I send your messages to Claude (Anthropic's AI) to answer them, and keep them until "
        "Jan 31."
    ),
    forget_ask=(
        "This deletes your messages here and your account in this bot, and the bot can't act "
        "as you any more. Your name stays on the event's guest list and in its books (they "
        "must stay right) - ask the host if you want to be removed. To use the bot again "
        "you'd need a new invite link.\n\nDelete everything?"
    ),
    forget_button="Yes, delete",
    forget_expired="That question is too old. Send /forget again if you still want it.",
    action_confirm="✅ Confirm",
    action_cancel="✖️ Cancel",
    action_done="Done ✅",
    action_cancelled="Cancelled - nothing was changed.",
    action_failed="That didn't go through: {reason}",
    action_expired=(
        "That button has expired or was already used - ask me again if you still want it."
    ),
    action_lost="(I couldn't show the Confirm button - please ask me again.)",
    action_replaced="(The earlier Confirm button no longer works.)",
    action_maybe_line="⚠️ {line} - it may have happened, please check before asking again",
    action_not_run_line="⏹ Not done: {line}",
    notice_paid_you="💸 {who} recorded that they paid you {amount}.",
    notice_you_paid="💸 {who} recorded that you paid them {amount}. If that's not right, tell me.",
    notice_share='🧾 {who} added an expense: "{what}", {amount}. Your share: {share}.',
    notice_share_changed=(
        '🧾 {who} changed the expense "{what}" ({amount}). Your share now: {share}.'
    ),
    notice_expense_changed='🧾 {who} changed your expense "{what}" ({amount}).',
    notice_santa=(
        '🎅 The Secret Santa draw is done! If you take part, ask me "who is my Santa target?"'
    ),
    notice_joined='👋 {who} joined "{title}".',
    forgotten="Done - I've deleted your messages and your account here.",
    busy="One moment - I'm still answering your previous messages. Send this again when I'm done.",
    daily_limit=(
        "That's {limit} messages today - my limit for one person per day. Write to me again "
        "tomorrow (it restarts at midnight, Israel time)."
    ),
    text_only=(
        "I can't open voice messages, photos or stickers yet - please write it to me as a "
        "text message."
    ),
    cmd_start="Show the buttons",
    cmd_help="What I can do",
    cmd_reset="Start our chat fresh (if I get confused)",
    cmd_forget="Delete your messages and account here",
    cmd_whatsnew="What's new in the bot",
    cmd_spotify="Connect Spotify for the party playlists",
    share_invite="📤 Share invite",
    share_invite_text="Join the party! Tap the link to sign up in the bot 🎉",
    menu_list="🛒 List",
    menu_money="💰 Debts",
    menu_santa="🎅 Santa",
    menu_guests="👥 Guests",
    menu_music="🎵 Music",
    menu_help="❓ Help",
    menu_placeholder="e.g. add milk · pizza 200 for all",
    cmd_new_event="Create an event, step by step",
    cmd_invite="An invite link for your guests",
    ev_hint_title="e.g. Dana's birthday",
    ev_hint_date="e.g. 31.12",
    ev_hint_time="e.g. 20:30",
    ev_hint_place="e.g. Herzl 5, Tel Aviv",
    ev_hint_budget="e.g. 1500",
    ev_ask_title="🎉 New event! What is it? Tap one below or type a name.",
    ev_presets=("🎄 New Year party", "🎂 Birthday", "🍖 BBQ"),
    ev_default_title="Party",
    ev_ask_date="📅 When? Type the date, like 31.12",
    ev_weekdays=("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
    ev_ask_time="🕗 What time does it start? Type it, or ⏭ Skip.",
    ev_ask_place="📍 Where? Type the address, or tap 🏠 At my place.",
    ev_at_home="🏠 At my place",
    ev_ask_budget="💵 A budget for the shopping, in ₪? Type the amount, or ⏭ Skip.",
    ev_skip="⏭ Skip",
    ev_cancel="✖️ Cancel",
    ev_create="✅ Create",
    ev_confirm="{summary}\n\nCreate it?",
    ev_created=(
        "🎉 {title} is created! Send /invite (in the ☰ Menu) to get a link for your guests. "
        "Anything else (the list, Santa) - just write to me."
    ),
    ev_cancelled="OK, no new event.",
    ev_nothing_open="No new event is being made now. To start one, send /newevent.",
    ev_maybe_created=(
        "I sent the event, but no answer came back - it MAY already be made. Check your "
        "events (or ask me) before creating it again."
    ),
    ev_old_question="That question is old - answer the last one.",
    ev_use_buttons="Tap ✅ Create or ✖️ Cancel below.",
    ev_bad_date="I didn't get that date. Type it like 31.12 or 31.12.2026.",
    ev_past_date="That date has passed. Which date?",
    ev_bad_time="I didn't get that time. Type it like 20:30.",
    ev_bad_budget="I didn't get that amount. Type a number, like 1500.",
    ev_too_long="That's too long - at most {max} characters.",
    ev_starts_at="Starts at {time}",
    inv_none="You don't host an event yet. Send /newevent to make one.",
    inv_pick="Which event is the invite for?",
    inv_ready="Invite link for {title}:\n{link}\n\nTap 📤 to send it to friends.",
    money_no_events="You're not in any event yet.",
    money_no_expenses=('No expenses yet. To add one, write e.g. "pizza 200, split with everyone".'),
    money_expenses="Expenses:",
    money_total="Total: {amount}",
    money_paid="Already paid back:",
    money_who_pays="Who pays whom:",
    money_even="Everyone is even ✅",
    money_expense_line="{what} — {amount}, paid by {who}",
    money_paid_line="{payer} paid {payee} {amount}",
    money_transfer_line="{payer} pays {payee} {amount}",
    rem_tomorrow="⏰ Tomorrow: {title}!",
    rem_where="📍 {place}",
    rem_notes="📝 {notes}",
    rem_bringing="You're bringing: {items}.",
    rem_nothing_yet="You haven't picked anything to bring yet.",
    rem_open='Still open on the list: {items}. Write e.g. "I\'ll bring {first}".',
    rem_all_taken="Everything on the list is taken ✅",
    rem_add_expenses=(
        "💰 Thanks for coming to {title}! Did you pay for anything? Write it here so the "
        'split is right, e.g. "pizza 200, split with everyone". Soon everyone gets their '
        "own settle-up."
    ),
    rem_after="💰 Settle-up for {title}:",
    rem_you_pay="You pay {name} {amount}",
    rem_pays_you="{name} pays you {amount}",
    rem_even="You're even ✅",
    rem_after_more="Tap 💰 to see all the expenses.",
    rem_digest_days="🗓 {title} is in {days} days.",
    rem_unclaimed="Nobody is bringing yet: {items}",
    rem_silent="Haven't picked anything yet: {names}",
    rem_all_set="Everything on the list is covered ✅",
    spotify_connect=(
        "Tap the button to connect your Spotify (once). If you're already logged in to "
        "Spotify, it connects right away - I'll tell you here."
    ),
    spotify_button="🎵 Connect Spotify",
    spotify_only_host="Only the party's host connects Spotify. Just ask me for a song!",
    spotify_not_set_up="Spotify isn't set up on this bot yet (SPOTIFY_CLIENT_ID / SECRET).",
    spotify_connect_local=(
        "Tap the button to connect your Spotify (once) - on this computer: the page it comes "
        "back to runs on it. I'll tell you here when it's done. (If that page doesn't load, "
        "copy its address from the browser and paste it here.)"
    ),
    spotify_connected="Spotify is connected ✅ Guests can ask me for songs now.",
    spotify_already="Spotify is already connected ✅ (To connect again: /spotify again)",
    spotify_no_party=(
        "Create a party first - music works in your own parties. Then send /spotify again."
    ),
    spotify_no_account="Send /start first and give your name - then /spotify.",
    spotify_not_connected="That didn't work (an old or wrong address?). Send /spotify again.",
    about="Party planner: who brings what, the shopping list, shared expenses, Secret Santa.",
    description=(
        "I help friends plan a party: who brings what, the shopping list, shared expenses "
        "and who owes whom, and a private Secret Santa. To join, open the invite link from "
        "the party's host.\n\n"
        "Messages go to Claude (Anthropic's AI) to answer them and are kept until Jan 31."
    ),
)

HE = Texts(
    not_open="היי! כדי להשתמש בי, פתחו את קישור ההזמנה ממארח המסיבה. (מספר הטלגרם שלך: {user_id}.)",
    ai_trouble="סליחה, אני לא מצליח לחשוב כרגע (הייתה תקלה בשירות ה-AI). נסו שוב בעוד דקה.",
    planner_trouble=(
        "סליחה, אין לי גישה למתכנן האירועים כרגע (אולי הוא עוד מתעורר). נסו שוב בעוד דקה."
    ),
    too_slow="סליחה, זה לקח יותר מדי זמן ועצרתי. נסו שוב בעוד דקה.",
    our_bug="סליחה, משהו השתבש אצלי. נסו שוב, או נסחו את זה אחרת.",
    already_done=(
        "לפני זה כבר הספקתי לעשות: {done}. "
        "כדאי לבדוק לפני שמבקשים שוב, כדי ששום דבר לא ייעשה פעמיים."
    ),
    maybe_done=(
        "הייתי באמצע הפעולה הזו כשהכול נעצר, אז ייתכן שהיא בוצעה: {doing}. "
        "כדאי לבדוק לפני שמבקשים שוב."
    ),
    empty="סליחה, אין לי תשובה לזה. אפשר לנסח את זה אחרת?",
    reset_done="בוצע - מתחילים את השיחה מחדש. האירועים, הרשימה והכסף נשארים כמו שהיו.",
    ask_name=(
        "היי! אני EventerBot, אני עוזר לתכנן את המסיבה. קודם כול: איזה שם האחרים יראו? "
        "רק השם - אפשר ללחוץ על הכפתור כדי להשתמש בשם שלך בטלגרם, או לכתוב שם אחר.\n\n"
        "כדאי לדעת: אני שולח את ההודעות שלך ל-Claude (הבינה המלאכותית של Anthropic) כדי לענות "
        "עליהן, ושומר אותן עד 31 בינואר. ‎/forget מוחק את שלך."
    ),
    name_again=(
        "רק השם בבקשה (עד {max} תווים, למשל: דנה). או ללחוץ על הכפתור כדי להשתמש בשם שלך בטלגרם."
    ),
    confirm_name='האחרים יראו אותך בשם "{name}". נכון?',
    name_yes="כן",
    name_change="לשנות",
    old_button="הכפתור הזה שייך לשאלה ישנה - השתמשו בבקשה בחדשה.",
    ask_name_short="בסדר - איזה שם האחרים יראו?",
    joined=(
        'ברוכים הבאים ל"{title}", {name}! 🎉\n'
        "אני העוזר של המסיבה. כתבו לי כמו לחבר, למשל:\n"
        "• אביא 2 בקבוקי יין\n"
        "• תוסיף צ'יפס לרשימה\n"
        "• פיצה 200, לחלק בין כולם\n"
        "הכפתורים למטה מראים את הרשימה, החובות, הסנטה שלכם והאורחים. כסף, סנטה ומחיקות "
        "מחכים ללחיצה שלכם על ✅ לאשר.\n\n"
        "קודם כל: יש משהו שאתם לא אוכלים או שותים?"
    ),
    joined_more='ברוכים הבאים ל"{title}", {name}! 🎉 יש משהו שאתם לא אוכלים או שותים?',
    bad_invite="קישור ההזמנה הזה לא עבד (הקוד שגוי, פג תוקפו או נוצל). בקשו מהמארח קישור חדש.",
    invite_removed="המארח הסיר אותך מהאירוע הזה, לכן אי אפשר להצטרף אליו שוב.",
    invite_too_many=(
        "יותר מדי קודי הזמנה שלא עבדו. חכו קצת (עד שעה), ואז פתחו שוב את הקישור מהמארח."
    ),
    already_joined='כבר הצטרפת ל"{title}". פשוט כתבו לי!',
    welcome_owner=(
        "ברוכים הבאים, {name}! כדי ליצור אירוע, כתבו לי שם, תאריך ומקום, למשל: "
        '"מסיבת סילבסטר ב-31 בדצמבר אצלי".'
    ),
    hello="היי {name}! פשוט כתבו לי במילים רגילות. ‎/help מראה מה אני יודע לעשות.",
    help=(
        "אני EventerBot, אני עוזר לתכנן את המסיבה. כתבו לי במילים רגילות - בעברית, ברוסית "
        "או באנגלית.\n\n"
        "🛒 רשימת קניות\n"
        "• מה כדאי לי להביא?\n"
        "• אביא 2 בקבוקי יין\n"
        "• תוסיף צ'יפס וקולה לרשימה\n"
        "• קניתי את הקולה\n\n"
        "💰 כסף\n"
        "• פיצה 200, לחלק בין כולם\n"
        "• שילמתי לדנה 50\n"
        "• מי חייב למי?\n\n"
        "🎅 סנטה סודי\n"
        "• למי אני הסנטה הסודי?\n"
        "• רשימת המשאלות שלי: ספרים, גרביים\n"
        "• אני לא משתתף/ת\n\n"
        "🎵 מוזיקה (אחרי שהמארח חיבר את ספוטיפיי)\n"
        "• תוסיף את Despacito - או שלחו קישור לשיר\n"
        "• תוריד את השיר האחרון שלי\n\n"
        "הכפתורים מתחת לצ'אט שואלים את אותו הדבר בלחיצה אחת: 🛒 הרשימה, 💰 מי משלם למי, "
        "🎅 למי אתם הסנטה, 👥 האורחים, 🎵 הפלייליסט.\n\n"
        "כסף, שינויים בסנטה ומחיקות מחכים ללחיצה שלכם על ✅ לאשר.\n\n"
        "רוצים להביא חבר? בקשו מהמארח קישור הזמנה - הוא יכול לשלוח אותו עם הכפתור 📤 שיתוף.\n"
        "למארחים (בתפריט ☰): \u200e/newevent שואל מה, מתי ואיפה שלב אחרי שלב; \u200e/invite יוצר "
        'קישור לשיתוף. או כתבו: "תפעיל סנטה סודי". /spotify בשביל הפלייליסט.\n\n'
        "/start - להחזיר את הכפתורים\n"
        "/reset - להתחיל את השיחה מחדש אם התבלבלתי (האירועים, הרשימה והכסף נשארים)\n"
        "/whatsnew - מה חדש בבוט\n"
        "/forget - למחוק את החשבון וההודעות שלך כאן\n\n"
        "אני שולח את ההודעות שלך ל-Claude (הבינה המלאכותית של Anthropic) כדי לענות עליהן, "
        "ושומר אותן עד 31 בינואר."
    ),
    forget_ask=(
        "זה מוחק את ההודעות שלך כאן ואת החשבון שלך בבוט, והבוט לא יוכל לפעול בשמך יותר. "
        "השם שלך נשאר ברשימת האורחים ובחשבונות של האירוע (הם צריכים להישאר נכונים) - אפשר "
        "לבקש מהמארח להסיר אותך. כדי להשתמש בבוט שוב יהיה צורך בקישור הזמנה חדש.\n\n"
        "למחוק הכול?"
    ),
    forget_button="כן, למחוק",
    forget_expired="השאלה הזו ישנה מדי. שלחו ‎/forget שוב אם עדיין רוצים.",
    action_confirm="✅ לאשר",
    action_cancel="✖️ לבטל",
    action_done="בוצע ✅",
    action_cancelled="בוטל - שום דבר לא השתנה.",
    action_failed="זה לא הצליח: {reason}",
    action_expired="הכפתור הזה כבר לא בתוקף או שכבר נלחץ - בקשו ממני שוב אם עדיין רוצים.",
    action_lost="(לא הצלחתי להציג את כפתור האישור - בקשו ממני שוב.)",
    action_replaced="(כפתור האישור הקודם כבר לא פעיל.)",
    action_maybe_line="⚠️ {line} - ייתכן שזה בוצע, בדקו לפני שמבקשים שוב",
    action_not_run_line="⏹ לא בוצע: {line}",
    notice_paid_you="💸 {who} רשם/ה ששילם/ה לך {amount}.",
    notice_you_paid="💸 {who} רשם/ה ששילמת לו/לה {amount}. אם זה לא נכון, ספרו לי.",
    notice_share='🧾 {who} הוסיף/ה הוצאה: "{what}", {amount}. החלק שלך: {share}.',
    notice_share_changed='🧾 {who} שינה/תה את ההוצאה "{what}" ({amount}). החלק שלך עכשיו: {share}.',
    notice_expense_changed='🧾 {who} שינה/תה את ההוצאה שלך "{what}" ({amount}).',
    notice_santa='🎅 ההגרלה של הסנטה הסודי בוצעה! אם אתם משתתפים, שאלו אותי "מי היעד שלי בסנטה?"',
    notice_joined='👋 {who} הצטרף/ה ל"{title}".',
    forgotten="בוצע - מחקתי את ההודעות שלך ואת החשבון שלך כאן.",
    busy="רגע אחד - אני עוד עונה על ההודעות הקודמות שלך. שלחו את זה שוב כשאסיים.",
    daily_limit=(
        "זה כבר {limit} הודעות היום - המגבלה שלי לאדם אחד ביום. כתבו לי שוב מחר "
        "(היא מתחילה מחדש בחצות, שעון ישראל)."
    ),
    text_only=(
        "אני עוד לא יכול לפתוח הודעות קוליות, תמונות או מדבקות - בבקשה כתבו לי את זה בהודעת טקסט."
    ),
    cmd_start="להציג את הכפתורים",
    cmd_help="מה אני יודע לעשות",
    cmd_reset="להתחיל את השיחה מחדש (אם התבלבלתי)",
    cmd_forget="למחוק את ההודעות והחשבון שלך כאן",
    cmd_whatsnew="מה חדש בבוט",
    cmd_spotify="לחבר את ספוטיפיי לפלייליסטים של המסיבות",
    share_invite="📤 לשתף הזמנה",
    share_invite_text="בואו למסיבה! לחצו על הקישור כדי להצטרף בבוט 🎉",
    menu_list="🛒 רשימה",
    menu_money="💰 חובות",
    menu_santa="🎅 סנטה",
    menu_guests="👥 אורחים",
    menu_music="🎵 מוזיקה",
    menu_help="❓ עזרה",
    menu_placeholder="למשל: תוסיף חלב · פיצה 200 לכולם",
    cmd_new_event="ליצור אירוע, שלב אחרי שלב",
    cmd_invite="קישור הזמנה לאורחים",
    ev_hint_title="למשל: יום ההולדת של דנה",
    ev_hint_date="למשל 31.12",
    ev_hint_time="למשל 20:30",
    ev_hint_place="למשל: הרצל 5, תל אביב",
    ev_hint_budget="למשל 1500",
    ev_ask_title="🎉 אירוע חדש! מה האירוע? לחצו על אחד למטה או כתבו שם.",
    ev_presets=("🎄 מסיבת סילבסטר", "🎂 יום הולדת", "🍖 על האש"),
    ev_default_title="מסיבה",
    ev_ask_date="📅 מתי? כתבו את התאריך, למשל 31.12",
    ev_weekdays=("שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת", "ראשון"),
    ev_ask_time="🕗 באיזו שעה מתחילים? כתבו, או ⏭ לדלג.",
    ev_ask_place="📍 איפה? כתבו כתובת, או לחצו 🏠 אצלי.",
    ev_at_home="🏠 אצלי",
    ev_ask_budget="💵 תקציב לקניות, ב-₪? כתבו סכום, או ⏭ לדלג.",
    ev_skip="⏭ לדלג",
    ev_cancel="✖️ ביטול",
    ev_create="✅ ליצור",
    ev_confirm="{summary}\n\nליצור?",
    ev_created=(
        "🎉 {title} נוצר! שלחו \u200e/invite (בתפריט ☰) כדי לקבל קישור לאורחים. כל השאר "
        "(הרשימה, סנטה) - פשוט כתבו לי."
    ),
    ev_cancelled="בסדר, בלי אירוע חדש.",
    ev_nothing_open="כרגע לא נוצר אירוע חדש. כדי להתחיל, שלחו ‎/newevent.",
    ev_maybe_created=(
        "שלחתי את האירוע, אבל לא הגיעה תשובה - ייתכן שהוא כבר נוצר. בדקו את האירועים שלכם "
        "(או שאלו אותי) לפני שיוצרים שוב."
    ),
    ev_old_question="השאלה הזו ישנה - ענו על האחרונה.",
    ev_use_buttons="לחצו על ✅ ליצור או ✖️ ביטול למטה.",
    ev_bad_date="לא הבנתי את התאריך. כתבו למשל 31.12 או 31.12.2026.",
    ev_past_date="התאריך הזה כבר עבר. איזה תאריך?",
    ev_bad_time="לא הבנתי את השעה. כתבו למשל 20:30.",
    ev_bad_budget="לא הבנתי את הסכום. כתבו מספר, למשל 1500.",
    ev_too_long="ארוך מדי - עד {max} תווים.",
    ev_starts_at="מתחילים ב-{time}",
    inv_none="עדיין אין לכם אירוע שאתם מארחים. שלחו \u200e/newevent כדי ליצור.",
    inv_pick="לאיזה אירוע ההזמנה?",
    inv_ready="קישור הזמנה ל{title}:\n{link}\n\nלחצו על 📤 כדי לשלוח לחברים.",
    money_no_events="אתם עדיין לא באף אירוע.",
    money_no_expenses='עדיין אין הוצאות. כדי להוסיף, כתבו למשל "פיצה 200, לחלק בין כולם".',
    money_expenses="הוצאות:",
    money_total="סה״כ: {amount}",
    money_paid="כבר הוחזר:",
    money_who_pays="מי משלם למי:",
    money_even="כולם מאוזנים ✅",
    money_expense_line="{what} — {amount}, שילם/ה: {who}",
    money_paid_line="החזיר/ה: {payer}, קיבל/ה: {payee}, {amount}",
    money_transfer_line="משלם/ת: {payer}, מקבל/ת: {payee}, {amount}",
    rem_tomorrow="⏰ מחר: {title}!",
    rem_where="📍 {place}",
    rem_notes="📝 {notes}",
    rem_bringing="אתם מביאים: {items}.",
    rem_nothing_yet="עדיין לא בחרתם מה להביא.",
    rem_open='עדיין פתוח ברשימה: {items}. כתבו למשל "אני אביא {first}".',
    rem_all_taken="כל מה שברשימה כבר נלקח ✅",
    rem_add_expenses=(
        "💰 תודה שבאתם ל{title}! שילמתם על משהו? כתבו לי כאן כדי שהחלוקה תהיה נכונה, למשל "
        '"פיצה 200, לחלק בין כולם". בקרוב כל אחד יקבל את החשבון שלו.'
    ),
    rem_after="💰 החשבון של {title}:",
    rem_you_pay="אתם משלמים ל{name} {amount}",
    rem_pays_you="{name} משלם/ת לכם {amount}",
    rem_even="אתם מאוזנים ✅",
    rem_after_more="לחצו על 💰 כדי לראות את כל ההוצאות.",
    rem_digest_days="🗓 {title} בעוד {days} ימים.",
    rem_unclaimed="עדיין אף אחד לא מביא: {items}",
    rem_silent="עדיין לא בחרו מה להביא: {names}",
    rem_all_set="כל מה שברשימה מכוסה ✅",
    spotify_connect=(
        "לחצו על הכפתור כדי לחבר את הספוטיפיי שלכם (פעם אחת). אם אתם כבר מחוברים לספוטיפיי, "
        "זה יתחבר מיד - אגיד לכם כאן."
    ),
    spotify_button="🎵 לחבר את ספוטיפיי",
    spotify_only_host="רק מארח המסיבה מחבר את ספוטיפיי. פשוט בקשו ממני שיר!",
    spotify_not_set_up="ספוטיפיי עוד לא מוגדר בבוט הזה (SPOTIFY_CLIENT_ID / SECRET).",
    spotify_connect_local=(
        "לחצו על הכפתור כדי לחבר את הספוטיפיי (פעם אחת) - במחשב הזה: הדף שחוזרים אליו רץ "
        "עליו. אגיד לכם כאן כשזה יסתיים. (אם הדף לא נפתח, העתיקו את הכתובת שלו והדביקו כאן.)"
    ),
    spotify_connected="ספוטיפיי מחובר ✅ האורחים יכולים לבקש ממני שירים עכשיו.",
    spotify_already="ספוטיפיי כבר מחובר ✅ (כדי לחבר מחדש: /spotify again)",
    spotify_no_party="קודם צרו מסיבה - המוזיקה עובדת במסיבות שלכם. אחר כך שלחו /spotify שוב.",
    spotify_no_account="קודם שלחו /start ותנו את השם שלכם - ואז /spotify.",
    spotify_not_connected="זה לא עבד (כתובת ישנה או שגויה?). שלחו /spotify שוב.",
    about="מתכנן מסיבות: מי מביא מה, רשימת קניות, הוצאות משותפות, סנטה סודי.",
    description=(
        "אני עוזר לחברים לתכנן מסיבה: מי מביא מה, רשימת הקניות, הוצאות משותפות ומי חייב "
        "למי, וסנטה סודי פרטי. כדי להצטרף, פתחו את קישור ההזמנה ממארח המסיבה.\n\n"
        "ההודעות נשלחות ל-Claude (הבינה המלאכותית של Anthropic) כדי לענות עליהן, ונשמרות עד "
        "31 בינואר."
    ),
)

RU = Texts(
    not_open=(
        "Привет! Чтобы пользоваться мной, открой ссылку-приглашение от организатора вечеринки. "
        "(Твой Telegram id: {user_id}.)"
    ),
    ai_trouble=(
        "Извини, я сейчас не могу думать (сбой у AI-сервиса). Попробуй ещё раз через минуту."
    ),
    planner_trouble=(
        "Извини, не могу достучаться до планировщика (возможно, он ещё просыпается). "
        "Попробуй ещё раз через минуту."
    ),
    too_slow=(
        "Извини, это заняло слишком много времени, и я остановился. Попробуй ещё раз через минуту."
    ),
    our_bug="Извини, у меня что-то сломалось. Попробуй ещё раз или скажи по-другому.",
    already_done=(
        "До этого я уже успел сделать: {done}. "
        "Проверь, прежде чем просить снова, чтобы ничего не сделать дважды."
    ),
    maybe_done=(
        "Я как раз делал это, когда всё остановилось, так что это могло выполниться: {doing}. "
        "Проверь, прежде чем просить снова."
    ),
    empty="Извини, мне нечего на это ответить. Можешь сказать по-другому?",
    reset_done="Готово - начинаем разговор заново. События, список и деньги остались как были.",
    ask_name=(
        "Привет! Я EventerBot, помогаю планировать вечеринку. Сначала: какое имя будут видеть "
        "остальные? Только имя - нажми на кнопку, чтобы взять имя из Telegram, или напиши "
        "другое.\n\n"
        "Важно: я отправляю твои сообщения Claude (ИИ от Anthropic), чтобы ответить на них, и "
        "храню их до 31 января. /forget удаляет твои."
    ),
    name_again=(
        "Только имя, пожалуйста (до {max} символов, например: Даша). Или нажми на кнопку, "
        "чтобы взять имя из Telegram."
    ),
    confirm_name="Остальные увидят тебя как «{name}». Всё верно?",
    name_yes="Да",
    name_change="Изменить",
    old_button="Эта кнопка от старого вопроса - пожалуйста, используй последний.",
    ask_name_short="Хорошо - какое имя будут видеть остальные?",
    joined=(
        "Добро пожаловать на «{title}», {name}! 🎉\n"
        "Я помощник вечеринки. Пиши мне как другу, например:\n"
        "• я принесу 2 бутылки вина\n"
        "• добавь чипсы в список\n"
        "• пицца 200, делим на всех\n"
        "Кнопки внизу показывают список, долги, твоего Санту и гостей. Деньги, Санта и "
        "удаление ждут, пока ты нажмёшь ✅ Подтвердить.\n\n"
        "Для начала: есть что-то, что ты не ешь или не пьёшь?"
    ),
    joined_more=(
        "Добро пожаловать на «{title}», {name}! 🎉 Есть что-то, что ты не ешь или не пьёшь?"
    ),
    bad_invite=(
        "Эта ссылка-приглашение не сработала (код неверный, устарел или уже использован). "
        "Попроси у организатора новую."
    ),
    invite_removed="Организатор удалил тебя из этого события, поэтому снова присоединиться нельзя.",
    invite_too_many=(
        "Слишком много неработающих кодов. Подожди немного (до часа) и снова открой ссылку "
        "от организатора."
    ),
    already_joined="Ты уже в «{title}». Просто пиши мне!",
    welcome_owner=(
        "Добро пожаловать, {name}! Чтобы создать событие, напиши его название, дату и место, "
        "например: «Новогодняя вечеринка 31 декабря у меня»."
    ),
    hello="Привет, {name}! Просто пиши мне обычными словами. /help покажет, что я умею.",
    help=(
        "Я EventerBot, помогаю планировать вечеринку. Пиши мне обычными словами - по-русски, "
        "на иврите или по-английски.\n\n"
        "🛒 Список покупок\n"
        "• что мне принести?\n"
        "• я принесу 2 бутылки вина\n"
        "• добавь чипсы и колу в список\n"
        "• я купил колу\n\n"
        "💰 Деньги\n"
        "• пицца 200, делим на всех\n"
        "• я отдал Дане 50\n"
        "• кто кому должен?\n\n"
        "🎅 Тайный Санта\n"
        "• кто мой подопечный?\n"
        "• мой список желаний: книги, носки\n"
        "• я не участвую\n\n"
        "🎵 Музыка (когда организатор подключит Spotify)\n"
        "• добавь Despacito - или пришли ссылку на песню\n"
        "• убери мою последнюю песню\n\n"
        "Кнопки под чатом спрашивают то же самое одним нажатием: 🛒 список, 💰 кто кому "
        "платит, 🎅 твой подопечный, 👥 гости, 🎵 плейлист.\n\n"
        "Деньги, изменения в Санте и удаление ждут, пока ты нажмёшь ✅ Подтвердить.\n\n"
        "Хочешь позвать друга? Попроси у организатора ссылку-приглашение - он может отправить "
        "её кнопкой 📤 Поделиться.\n"
        "Организатору (в меню ☰): /newevent спросит что, когда и где по шагам; /invite "
        "сделает ссылку, чтобы поделиться. Или напиши: «включи Тайного Санту». /spotify для "
        "плейлиста вечеринки.\n\n"
        "/start - вернуть кнопки\n"
        "/reset - начать разговор заново, если я запутался (события, список и деньги "
        "остаются)\n"
        "/whatsnew - что нового в боте\n"
        "/forget - удалить твой аккаунт и сообщения здесь\n\n"
        "Я отправляю твои сообщения Claude (ИИ от Anthropic), чтобы ответить на них, и храню "
        "их до 31 января."
    ),
    forget_ask=(
        "Это удалит твои сообщения здесь и твой аккаунт в боте, и бот больше не сможет "
        "действовать от твоего имени. Твоё имя останется в списке гостей и в расчётах события "
        "(они должны сходиться) - попроси организатора, если хочешь, чтобы тебя удалили. "
        "Чтобы снова пользоваться ботом, понадобится новая ссылка-приглашение.\n\nУдалить всё?"
    ),
    forget_button="Да, удалить",
    forget_expired="Этот вопрос уже устарел. Отправь /forget ещё раз, если всё ещё хочешь.",
    action_confirm="✅ Подтвердить",
    action_cancel="✖️ Отменить",
    action_done="Готово ✅",
    action_cancelled="Отменено - ничего не изменилось.",
    action_failed="Не получилось: {reason}",
    action_expired="Эта кнопка устарела или уже нажата - попроси меня ещё раз, если всё ещё нужно.",
    action_lost="(Не получилось показать кнопку подтверждения - попроси меня ещё раз.)",
    action_replaced="(Предыдущая кнопка подтверждения больше не работает.)",
    action_maybe_line="⚠️ {line} - возможно, это уже сделано, проверь, прежде чем просить снова",
    action_not_run_line="⏹ Не сделано: {line}",
    notice_paid_you="💸 {who} записал(а), что заплатил(а) тебе {amount}.",
    notice_you_paid=(
        "💸 {who} записал(а), что ты заплатил(а) ему/ей {amount}. Если это не так, напиши мне."
    ),
    notice_share="🧾 {who} добавил(а) расход: «{what}», {amount}. Твоя доля: {share}.",
    notice_share_changed=(
        "🧾 {who} изменил(а) расход «{what}» ({amount}). Твоя доля теперь: {share}."
    ),
    notice_expense_changed="🧾 {who} изменил(а) твой расход «{what}» ({amount}).",
    notice_santa=(
        "🎅 Жеребьёвка Тайного Санты прошла! Если ты участвуешь, спроси меня «кто мой подопечный?»"
    ),
    notice_joined="👋 {who} присоединился(ась) к «{title}».",
    forgotten="Готово - я удалил твои сообщения и аккаунт здесь.",
    daily_limit=(
        "Это уже {limit} сообщений за сегодня - мой лимит для одного человека в день. Напиши "
        "мне снова завтра (лимит обновляется в полночь по израильскому времени)."
    ),
    text_only=(
        "Я пока не умею открывать голосовые, фото и стикеры - пожалуйста, напиши мне это текстом."
    ),
    busy=(
        "Минутку - я ещё отвечаю на твои предыдущие сообщения. Отправь это снова, когда я закончу."
    ),
    cmd_start="Показать кнопки",
    cmd_help="Что я умею",
    cmd_reset="Начать разговор заново (если я запутался)",
    cmd_forget="Удалить твои сообщения и аккаунт здесь",
    cmd_whatsnew="Что нового в боте",
    cmd_spotify="Подключить Spotify для плейлистов вечеринок",
    share_invite="📤 Поделиться приглашением",
    share_invite_text="Приходи на вечеринку! Нажми на ссылку, чтобы записаться в боте 🎉",
    menu_list="🛒 Список",
    menu_money="💰 Долги",
    menu_santa="🎅 Санта",
    menu_guests="👥 Гости",
    menu_music="🎵 Музыка",
    menu_help="❓ Помощь",
    menu_placeholder="напр. добавь молоко · пицца 200 на всех",
    cmd_new_event="Создать событие по шагам",
    cmd_invite="Ссылка-приглашение для гостей",
    ev_hint_title="напр. день рождения Даны",
    ev_hint_date="напр. 31.12",
    ev_hint_time="напр. 20:30",
    ev_hint_place="напр. Герцль 5, Тель-Авив",
    ev_hint_budget="напр. 1500",
    ev_ask_title="🎉 Новое событие! Что празднуем? Нажми внизу или напиши название.",
    ev_presets=("🎄 Новый год", "🎂 День рождения", "🍖 Шашлыки"),
    ev_default_title="Вечеринка",
    ev_ask_date="📅 Когда? Напиши дату, например 31.12",
    ev_weekdays=("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"),
    ev_ask_time="🕗 Во сколько начало? Напиши время или ⏭ Пропустить.",
    ev_ask_place="📍 Где? Напиши адрес или нажми 🏠 У меня.",
    ev_at_home="🏠 У меня",
    ev_ask_budget="💵 Бюджет на покупки, в ₪? Напиши сумму или ⏭ Пропустить.",
    ev_skip="⏭ Пропустить",
    ev_cancel="✖️ Отмена",
    ev_create="✅ Создать",
    ev_confirm="{summary}\n\nСоздать?",
    ev_created=(
        "🎉 {title} создано! Отправь /invite (в меню ☰), чтобы получить ссылку для гостей. "
        "Всё остальное (список, Санта) - просто напиши мне."
    ),
    ev_cancelled="Хорошо, без нового события.",
    ev_nothing_open="Сейчас новое событие не создаётся. Чтобы начать, отправь /newevent.",
    ev_maybe_created=(
        "Я отправил событие, но ответ не пришёл - возможно, оно уже создано. Проверь свои "
        "события (или спроси меня), прежде чем создавать снова."
    ),
    ev_old_question="Этот вопрос уже старый - ответь на последний.",
    ev_use_buttons="Нажми ✅ Создать или ✖️ Отмена внизу.",
    ev_bad_date="Не понял дату. Напиши, например, 31.12 или 31.12.2026.",
    ev_past_date="Эта дата уже прошла. Какая дата?",
    ev_bad_time="Не понял время. Напиши, например, 20:30.",
    ev_bad_budget="Не понял сумму. Напиши число, например 1500.",
    ev_too_long="Слишком длинно - не больше {max} символов.",
    ev_starts_at="Начало в {time}",
    inv_none="Ты пока не организатор ни одного события. Отправь /newevent, чтобы создать.",
    inv_pick="Для какого события приглашение?",
    inv_ready="Ссылка-приглашение на {title}:\n{link}\n\nНажми 📤, чтобы отправить друзьям.",
    money_no_events="Ты пока не участвуешь ни в одном событии.",
    money_no_expenses=(
        "Расходов пока нет. Чтобы добавить, напиши, например, «пицца 200, делим на всех»."
    ),
    money_expenses="Расходы:",
    money_total="Итого: {amount}",
    money_paid="Уже вернули:",
    money_who_pays="Кто кому платит:",
    money_even="Все в расчёте ✅",
    money_expense_line="{what} — {amount}, платил(а): {who}",
    money_paid_line="вернул(а): {payer}, получил(а): {payee}, {amount}",
    money_transfer_line="платит: {payer}, получает: {payee}, {amount}",
    rem_tomorrow="⏰ Завтра: {title}!",
    rem_where="📍 {place}",
    rem_notes="📝 {notes}",
    rem_bringing="Ты приносишь: {items}.",
    rem_nothing_yet="Ты пока не выбрал(а), что принести.",
    rem_open="Ещё открыто в списке: {items}. Напиши, например, «я принесу {first}».",
    rem_all_taken="Всё из списка уже разобрали ✅",
    rem_add_expenses=(
        "💰 Спасибо, что был(а) на «{title}»! Платил(а) за что-нибудь? Напиши мне здесь, "
        "чтобы всё поделилось правильно, например «пицца 200, делим на всех». Скоро каждый "
        "получит свой расчёт."
    ),
    rem_after="💰 Расчёт по «{title}»:",
    rem_you_pay="Ты платишь: {name}, {amount}",
    rem_pays_you="Тебе платит: {name}, {amount}",
    rem_even="Вы в расчёте ✅",
    rem_after_more="Нажми 💰, чтобы увидеть все расходы.",
    rem_digest_days="🗓 {title} - через {days} дн.",
    rem_unclaimed="Пока никто не приносит: {items}",
    rem_silent="Ещё ничего не выбрали: {names}",
    rem_all_set="Всё из списка закрыто ✅",
    spotify_connect=(
        "Нажми на кнопку, чтобы подключить свой Spotify (один раз). Если ты уже вошёл в "
        "Spotify, всё подключится сразу - я напишу здесь."
    ),
    spotify_button="🎵 Подключить Spotify",
    spotify_only_host=(
        "Spotify подключает только организатор вечеринки. Просто попроси у меня песню!"
    ),
    spotify_not_set_up="Spotify в этом боте ещё не настроен (SPOTIFY_CLIENT_ID / SECRET).",
    spotify_connect_local=(
        "Нажми на кнопку, чтобы подключить Spotify (один раз) - на этом компьютере: страница, "
        "на которую он вернётся, работает на нём. Я напишу здесь, когда всё готово. (Если "
        "страница не откроется, скопируй её адрес и вставь сюда.)"
    ),
    spotify_connected="Spotify подключён ✅ Теперь гости могут просить у меня песни.",
    spotify_already="Spotify уже подключён ✅ (Подключить заново: /spotify again)",
    spotify_no_party=(
        "Сначала создай вечеринку - музыка работает в твоих вечеринках. Потом пришли "
        "/spotify снова."
    ),
    spotify_no_account="Сначала пришли /start и назови своё имя - потом /spotify.",
    spotify_not_connected="Не получилось (старый или неверный адрес?). Пришли /spotify ещё раз.",
    about="Планировщик вечеринок: кто что приносит, список покупок, общие расходы, Тайный Санта.",
    description=(
        "Помогаю друзьям планировать вечеринку: кто что приносит, список покупок, общие "
        "расходы и кто кому должен, и Тайный Санта. Чтобы присоединиться, открой ссылку-"
        "приглашение от организатора.\n\n"
        "Сообщения отправляются Claude (ИИ от Anthropic), чтобы ответить на них, и хранятся "
        "до 31 января."
    ),
)

TEXTS: dict[Lang, Texts] = {"en": EN, "he": HE, "ru": RU}


def menu_labels(texts: Texts, *, music: bool = True) -> tuple[str, ...]:
    """The menu buttons, in keyboard order (3 + 3; 3 + 2 without music - 🎵 only shows
    when the bot has the music tools, S1)."""
    return (
        texts.menu_list,
        texts.menu_money,
        texts.menu_santa,
        texts.menu_guests,
        *((texts.menu_music,) if music else ()),
        texts.menu_help,
    )


# Every menu button's text in every language: never a name (front.py), and the ones
# answered without Claude are found by it (bot/handlers.py).
MENU_LABELS: frozenset[str] = frozenset(
    label for texts in TEXTS.values() for label in menu_labels(texts)
)

# Tools that change data, in plain words (for "I had already done this: ..."). Read-only
# tools are never shown. A test checks every changing tool of the real server is here.
TOOL_WORDS: dict[str, dict[Lang, str]] = {
    "add_expense": {"en": "add an expense", "he": "הוספת הוצאה", "ru": "добавить расход"},
    "music_add": {"en": "add a song", "he": "הוספת שיר", "ru": "добавить песню"},
    "music_remove": {"en": "remove a song", "he": "הסרת שיר", "ru": "убрать песню"},
    "add_item": {"en": "add an item", "he": "הוספת פריט", "ru": "добавить пункт"},
    "claim_item": {"en": "take an item", "he": "לקיחת פריט", "ru": "взять пункт"},
    "create_event": {"en": "create the event", "he": "יצירת האירוע", "ru": "создать событие"},
    "create_invite": {
        "en": "create an invite",
        "he": "יצירת הזמנה",
        "ru": "создать приглашение",
    },
    "delete_expense": {"en": "delete an expense", "he": "מחיקת הוצאה", "ru": "удалить расход"},
    "delete_item": {"en": "delete an item", "he": "מחיקת פריט", "ru": "удалить пункт"},
    "delete_payment": {"en": "delete a payment", "he": "מחיקת תשלום", "ru": "удалить платёж"},
    "join_event": {
        "en": "join the event",
        "he": "הצטרפות לאירוע",
        "ru": "присоединиться к событию",
    },
    "mark_item_done": {
        "en": "mark an item done",
        "he": "סימון פריט כבוצע",
        "ru": "отметить пункт выполненным",
    },
    "record_payment": {"en": "record a payment", "he": "רישום תשלום", "ru": "записать платёж"},
    "remove_guest": {"en": "remove a guest", "he": "הסרת אורח", "ru": "удалить гостя"},
    "reopen_item": {
        "en": "reopen an item",
        "he": "פתיחה מחדש של פריט",
        "ru": "снова открыть пункт",
    },
    "santa_draw": {
        "en": "the Secret Santa draw",
        "he": "הגרלת הסנטה הסודי",
        "ru": "жеребьёвка Тайного Санты",
    },
    "santa_reset": {
        "en": "reset the Secret Santa",
        "he": "איפוס הסנטה הסודי",
        "ru": "сбросить Тайного Санту",
    },
    "santa_setup": {
        "en": "set up the Secret Santa",
        "he": "הגדרת הסנטה הסודי",
        "ru": "настроить Тайного Санту",
    },
    "set_santa_participation": {
        "en": "change Secret Santa participation",
        "he": "שינוי השתתפות בסנטה הסודי",
        "ru": "изменить участие в Тайном Санте",
    },
    "set_santa_wishlist": {
        "en": "save a wishlist",
        "he": "שמירת רשימת משאלות",
        "ru": "сохранить список желаний",
    },
    "update_event": {"en": "change the event", "he": "עדכון האירוע", "ru": "изменить событие"},
    "update_expense": {"en": "change an expense", "he": "עדכון הוצאה", "ru": "изменить расход"},
    "update_item": {"en": "change an item", "he": "עדכון פריט", "ru": "изменить пункт"},
    "update_my_membership": {
        "en": "change your guest details",
        "he": "עדכון הפרטים שלך כאורח",
        "ru": "изменить твои данные гостя",
    },
}


def tool_words(name: str, lang: Lang) -> str:
    """A tool in plain words; a tool the bot doesn't know yet falls back to its name."""
    words = TOOL_WORDS.get(name)
    return words[lang] if words else name.replace("_", " ")


def readable(tool_names: list[str], lang: Lang) -> str:
    """create_event, add_item, add_item -> "create the event, add an item (×2)" """
    counts: dict[str, int] = {}
    for name in tool_names:
        counts[name] = counts.get(name, 0) + 1
    parts = [tool_words(name, lang) + (f" (×{n})" if n > 1 else "") for name, n in counts.items()]
    return ", ".join(parts)


def known_lang(stored: str) -> Lang:
    """A language read back from the database; anything unknown is English."""
    return stored if stored in TEXTS else "en"  # type: ignore[return-value]
