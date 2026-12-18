# Notes for the user, delivered through the assistant (Muse) - design

Approved by the owner on 2026-12-18.

## Why
The owner works in Muse (an assistant that talks to Job Hunter over the MCP connector), not in the chat where
the server is maintained. When the daily health check or the maintainer needs something from him, he should
hear it in Muse, without opening another app.

## Goals
- A maintainer (the daily check, or the maintenance chat) can leave a short note for the owner.
- While a note is open, every connector answer starts with it, so the assistant relays it.
- The assistant can save the owner's answer; the note then stops showing and the answer can be read back.
- The owner sees open notes on the Admin page and can dismiss them.

## Non-goals
- No push: the assistant only hears from Job Hunter when it asks something.
- No notes for other users; no notes between users.
- No free chat: a note is one short text with at most one answer.

## Anti-goals
- A note must never be shown to another user or be writable for another user.
- Notes must not flood the answers: at most 3 open, each at most 500 characters, gone after 7 days.

## Constraints
- The existing Muse chat must keep working: no change to existing tool names or arguments.
- PostgreSQL row-level security: notes belong to one user like every other per-user table.
- Only an admin's connector may leave notes (the owner is the only admin); others get a refusal.

## Approaches
1. **Notes in the connector answers (chosen).** New tools `leave_note`, `answer_note`, `read_notes`; every tool
   answer is prefixed with the open notes. Works with the existing chat, needs no new login or service.
2. WhatsApp or email to the owner. Rejected: the WhatsApp gateway (CallMeBot) accepts no new users, and the
   owner does not read the server's emails.
3. Writing into Muse directly. Not possible: Job Hunter cannot start a conversation there.

## Design
- Table `notes`: id, user_id, text, created_at, answer, answered_at, dismissed_at. RLS by user_id.
- `leave_note(text)`: admin connector only; refuses when 3 notes are open; text cut to 500 characters.
- Open note = no answer, not dismissed, younger than 7 days.
- Every tool answer (except `leave_note`, `read_notes`) starts with
  "📌 Message for <first name> from the Job Hunter maintainer (tell them now, then go on): [n<id>] <text>
  When they answer, save it with answer_note."
- `answer_note(note_id, answer)`: saves the owner's answer (max 1000 characters).
- `read_notes()`: the last 10 notes with their answers, for the maintainer.
- Admin page: card "Notes for you" listing open notes with a Dismiss button.
- The daily health check leaves a note when it reports a problem or has a question, and reads answers first.

## Left to the builder
Wording of the texts, exact placement on the Admin page, test layout.
