# Drive a session from Slack

The Slack bridge connects a running `clauz3 ui` session to Slack. You can then
prompt the agent by mentioning the bot, read its replies in the thread, and
approve or reject proofs from a direct message. The bridge runs in the session
server, and its tokens never reach the agent.

## Turn it on

1. Create a Slack app with a bot token (`xoxb-…`). It needs the
   `app_mentions:read`, `channels:history`, `groups:history`, `im:history`,
   `chat:write`, `channels:read`, `groups:read` and `im:write` scopes.
   Enabling Socket Mode is recommended. Create an app-level token (`xapp-…`)
   with `connections:write`, turn on Interactivity, and under Event
   Subscriptions subscribe the bot to `app_mention`, `message.im`,
   `message.channels` and `message.groups`. While Socket Mode is connected the
   bridge does not poll, so it sees only the events you subscribed to.
   Without Socket Mode the bridge polls your card threads, your direct
   message with the bot, and the bot's channels every few seconds. Slack's
   rate limits on history methods can then delay replies by a minute or more,
   and card buttons do not work.
2. Save the tokens and your own Slack member ID:

    ```
    clauz3 credentials set SLACK_BOT_TOKEN
    clauz3 credentials set SLACK_APP_TOKEN      # optional, for Socket Mode
    clauz3 credentials set SLACK_OPERATOR_USER_ID
    ```

    If a Slack tools library also uses `SLACK_BOT_TOKEN`, give the bridge its
    own Slack app and save its tokens as `SLACK_BRIDGE_BOT_TOKEN` and
    `SLACK_BRIDGE_APP_TOKEN` instead; they take precedence. With a shared bot
    token, an agent program could post or edit messages as the bridge,
    including rewriting a card after it is posted.

    If you leave out `SLACK_OPERATOR_USER_ID`, the bridge falls back to the
    owner of `SLACK_USER_TOKEN`, found with `auth.test`. Setting the ID
    explicitly is better: it does not depend on a token that Slack tools
    libraries also use.

3. Start the session server with the bridge enabled:

    ```
    CLAUZ3_SLACK_BRIDGE=1 clauz3 ui
    ```

    The bridge is off unless `CLAUZ3_SLACK_BRIDGE=1` is set, even when the
    tokens are saved for a Slack tools library.

## Use it

- Mention the bot (`@clauz3 list the files in this repo`), or send it a direct
  message. In a channel every prompt needs the mention, thread replies
  included. The reply appears in the same thread. Only turns started from Slack
  are posted there; turns you start in the browser stay in the browser.
- `status` shows the workspace, whether the agent is busy, and the active
  libraries. `stop` ends the current conversation. `new` starts a fresh one,
  unless a browser tab has the workspace open; in that case use the tab.
- Approval requests arrive as cards in your direct message with the bot. Like
  the web UI, a card lists the guarantees and the program, and flags coverage
  gaps, simulated tools and profile problems. Use the card's buttons (Socket Mode
  only), or reply in that card's own thread with `approve` or `reject`. Words posted anywhere
  else never count as decisions, and replies in a card's thread never reach
  the agent.
- Remembering a decision (*Always Allow*) needs the button or the web UI, so
  in polling mode it needs the web UI. A card that had to be truncated offers
  no *Always Allow*; review it in the web UI.

## Security

- Only the operator's Slack user can prompt the agent or record a decision.
- The agent's replies are posted to the thread you prompted from, and they can
  contain workspace data. Prompt from your direct message with the bot, not a
  shared channel, when that matters.
  Messages and clicks from anyone else are ignored.
- Buttons decide only on the card message the bridge posted for that
  request, and the approval service refuses a decision if the request was
  already decided or no longer matches the card. Cards that had to be
  truncated can only be rejected from Slack.
- Cards contain the program source, so they go only to your direct message
  with the bot. If the bot cannot open that conversation, it says so in your
  thread and you decide in the web UI.
- Nothing the bridge posts contains a token or the web UI sign-in link.
- The bridge ignores operator messages that carry an `app_id`, or that lack
  the `client_msg_id` Slack clients set. This makes it hard for a program
  posting as you through the Web API (for example with `SLACK_USER_TOKEN`) to
  prompt the agent or approve its own request. Slack does not document
  `client_msg_id` as client-only, so treat this as defense in depth: with
  Socket Mode, prefer the card buttons, which only a person can click. Text
  can never create a remembered rule.
