# auth

The `connect(service, scope)` effect lets a program ask you to connect a
service that an installed library declares in the `auth` section of its
`clauz3.yaml`. It goes through the prover and the approval card like any
other effect, and it returns only `"connected"`, `"not_connected"` or
`"denied"`. The token stays in Clauz3's credential store; the program and
the agent never see it.

```python
from cz3tools.auth.trusted import contracts as auth
from cz3tools.auth.trusted.effects import connect

import clauz3


@clauz3.guarantee(auth.grants_only("monarch", "read"))
def main() -> str:
    return connect("monarch", "read")
```

The approval card shows the guarantee in plain words ("Asks you to grant monarch read access, and no new access beyond it") and a fixed note that the
provider's consent page still asks you. Approving the program lets it *ask*;
you grant access on the consent page.

## Install

```bash
clauz3 install stdlib:auth
```

Libraries that use auth list `stdlib:auth` under `dependencies`, so it is
installed with them.

## Contracts

| Contract | Says |
| --- | --- |
| `grants_only(service, scope)` | every request is for `service` with `scope` |
| `connects_only_to(service)` | every request names `service` |
| `scope_only(scope)` | every request asks for `scope` |
| `connections_at_most(count)` | at most `count` requests |
| `no_connections()` | no requests |
| `no_guarantees()` | nothing |

See [connecting a service](https://normalform-ai.github.io/clauz3/how-to/connect-service/),
[declaring auth](https://normalform-ai.github.io/clauz3/how-to/declare-auth/) and the
[security model](https://normalform-ai.github.io/clauz3/explanation/auth-security/).
