"""Warmup email content: short, natural, generic messages (no links, images or tracking).

Content never carries tenant data — the shared pool spans tenants, so the only names used are the two mailboxes'
own display names, which each side already sees in the From / To headers.
"""

import random

SUBJECTS = [
    "Quick question", "Following up", "Catching up", "Thoughts on next week", "Plans for Thursday",
    "Notes from today", "A small update", "Checking in", "Coffee next week?", "That article you mentioned",
    "Weekend plans", "Re-scheduling our call", "Book recommendation", "Ideas for the offsite",
    "Lunch on Friday?", "The project timeline", "Draft for review", "Your feedback", "Travel next month",
    "Team update", "Happy Monday", "One more thing", "Getting started", "Quick favour", "Summary of the call",
]

OPENERS = [
    "Hope your week is going well.", "Hope you're doing well.", "Hope all is good on your side.",
    "Thanks again for the chat earlier.", "Hope the week has been kind to you.", "Good to hear from you last time.",
    "Hope you had a nice weekend.", "Just a quick note today.",
]

BODIES = [
    "I was thinking about what we discussed and I'd love to hear your take when you have a moment.",
    "Could we move our call to later in the week? Thursday afternoon works best for me.",
    "I put together a few notes from our last conversation. Let me know if I missed anything important.",
    "I came across a book I think you'd enjoy. Happy to lend it next time we meet.",
    "Are you free for a coffee sometime next week? There's a new place near the office I've wanted to try.",
    "I've been reorganising my schedule for the next month and wanted to check a couple of dates with you.",
    "The team made good progress this week. I'll share a fuller update once things settle.",
    "Do you still have the notes from the workshop? I'd like to go over a couple of points again.",
    "I'm planning a short trip next month and would value any tips you have.",
    "I finally finished the draft. It's rough, but I think the main idea is coming through.",
    "Quick one: do you remember the name of the tool you recommended a while back?",
    "We're thinking of trying a new format for the weekly meeting. Curious what you think.",
    "I've been reading more about this topic lately and it's more interesting than I expected.",
    "Thanks for the suggestion last time. It worked out really well.",
    "I'd like to plan something for the end of the month. Would early evening suit you?",
]

SECOND_LINES = [
    "No rush at all.", "Whenever suits you is fine.", "Let me know what works for you.",
    "Happy to talk it through on a call if that's easier.", "Talk soon.", "Looking forward to hearing from you.",
    "", "", "",
]

CLOSINGS = ["Best", "Thanks", "Cheers", "Kind regards", "All the best", "Speak soon", "Warm regards", "Many thanks"]

REPLIES = [
    "Thanks for the note! That sounds good to me.", "Great to hear from you. Yes, that works.",
    "Thanks, I'll take a look and get back to you.", "Sounds like a plan. Let's do it.",
    "Appreciate you sending this over.", "Good idea, count me in.", "Thanks! Thursday works well for me.",
    "Got it, thanks for letting me know.", "That's helpful, thank you.", "Lovely, speak soon then.",
    "Thanks for thinking of me. I'd like that.", "Perfect, I'll make a note of it.",
]


def _first_name(display: str) -> str:
    name = (display or "").strip().split(" ")[0]
    return name if name.isalpha() and len(name) <= 30 else ""


def _html(lines: list[str]) -> str:
    return "".join(f"<p>{line}</p>" for line in lines if line)


def compose(sender_name: str, recipient_name: str) -> tuple[str, str, str]:
    """A fresh warmup email: (subject, text, html)."""
    hi = _first_name(recipient_name)
    me = _first_name(sender_name)
    lines = [
        f"Hi {hi}," if hi else random.choice(["Hi,", "Hello,", "Hey there,"]),
        random.choice(OPENERS),
        random.choice(BODIES),
        random.choice(SECOND_LINES),
        f"{random.choice(CLOSINGS)},\n{me}" if me else f"{random.choice(CLOSINGS)}",
    ]
    lines = [line for line in lines if line]
    return random.choice(SUBJECTS), "\n\n".join(lines), _html([line.replace("\n", "<br>") for line in lines])


def compose_reply(subject: str, sender_name: str, recipient_name: str) -> tuple[str, str, str]:
    """A short reply in the same thread: (subject, text, html)."""
    hi = _first_name(recipient_name)
    me = _first_name(sender_name)
    lines = [
        f"Hi {hi}," if hi and random.random() < 0.6 else "",
        random.choice(REPLIES),
        f"{random.choice(CLOSINGS)},\n{me}" if me else random.choice(CLOSINGS),
    ]
    lines = [line for line in lines if line]
    subj = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    return subj, "\n\n".join(lines), _html([line.replace("\n", "<br>") for line in lines])
