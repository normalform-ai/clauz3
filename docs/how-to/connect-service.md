# Connect a service

Some libraries work with an account of yours: a budgeting app, a notes
service, a mail provider. Before their tools can act, you grant the library
access, either read only or read and write. You do this from the Libraries
page or by approving a program that asks; there is nothing to run in a
terminal.

## From the Libraries page

Each installed library that needs an account shows a **Connection** box with
its status: *Not connected*, *Waiting for consent…* or *Connected (read)*.

1. Choose the access to grant. Each option says in plain words what it
   allows; *write (includes read)* grants both.
2. Press **Connect**.
   - For an OAuth service the provider's consent page opens in a new tab. If
     the browser blocked the tab, use the **Open the consent page** link.
     Sign in and approve; the card switches to *Connected*.
   - For a token service, create a personal access token where the card's
     instructions say, paste it into the password field and press
     **Connect**. Clauz3 checks the token with the provider before saving.
3. **What connecting grants** links to the library's own explanation.

A library you have not installed shows the Connect button greyed out with
the reason. **Disconnect** revokes the token at the provider (when the
provider supports revocation) and forgets it.

## When a program asks

An agent may write a program that calls `connect("notes", "read")`. The
approval card shows what it asks for, for example:

> Asks you to grant notes read access, and no new access beyond it.

with a fixed note that the provider still asks you. Approving the program
only lets it *ask*: the consent page opens in your browser (or Clauz3 shows
the link) and you decide there. The program learns only whether you
connected, not the token.

The program waits up to 15 minutes for you. If you take longer, it carries
on as "not connected" and the run ends, but the Clauz3 session keeps
listening for another 15 minutes: finish the consent pages and the service
shows as connected on the Libraries page, ready for the next run.

## When a tool says "not connected"

If a program uses a tool before you have granted its scope, the run stops
with `not connected (read): Notes needs read access`. The run card in the
chat shows a **Connect Notes** button that opens the Libraries page at that
library with the needed scope selected.

## From the terminal

You can inspect and revoke connections without opening the UI:

```console
$ clauz3 credentials connect notes --scope read
notes: connected
$ clauz3 credentials list
notes: connected (read; keychain)
$ clauz3 credentials revoke notes
revoked notes
```

`list` never prints token values. See the
[security model](../explanation/auth-security.md) for where tokens are kept.
