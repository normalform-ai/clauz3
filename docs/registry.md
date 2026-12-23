# Registry

The list of installable `clauz3` trusted-layer libraries — the ones you pull
in with `clauz3 install gh:org/repo` rather than from `clauz3`'s own bundled
`stdlib:` set — with CI accreditation of each pinned version.

This page is the inverse of the [Standard library tools](reference/stdlib.md)
page: stdlib lives inside the `clauz3` wheel and is always available;
registry entries are externally-hosted and installed on demand.

Gmail drafts and sending through gog now ship as [stdlib:google_workspace](stdlib/google_workspace.md).
The former assistant repository's `email` domain is superseded by it and cannot
be installed beside it.

## The shared registry

The list of installable libraries lives in
[normalform-ai/clauz3-registry](https://github.com/normalform-ai/clauz3-registry),
in one `registry.yaml`. Each entry names a `gh:org/repo` source, pins a ref
(a tag or commit sha), and carries an **accreditation record** that CI writes:
whether the library's own proof cases and tests passed at that ref against a
stated clauz3, with case counts, the Z3 version and a link to the run. The
registry's README explains what accreditation does and does not mean: it shows
the library's own cases pass against the stated clauz3; it does not audit that
the trusted code faithfully implements its effects.

`clauz3 libraries` (and the agent's `libraries` tool) fetch that file from the
registry's `main` branch (`REGISTRY_REF` in `clauz3/libraries/registry.py`) when
the cached copy in the user-wide store is more than an hour old, and show each
entry's status. `clauz3 install`, setup and the Libraries view read only the
cached copy, so they never wait on the network:

```text
gh:normalform-ai/clauz3-tools-home [repository; not installed]
  Review installation to load this library's description and setup requirements.
  Registry: accredited against clauz3 0.3.1 on 2026-12-09
  Install: clauz3 install gh:normalform-ai/clauz3-tools-home@f9b84875becfb4b5d70bd71b962c14886a111978
```

The suggested install command pins the accredited ref. Once a copy is installed
that way, the listing shows one record for it, labelled `unverified:` with the
entry's record: its origin file names the accredited commit, but clauz3 does not
check the files against it, and a branch or tag ref never matches. The registry repository
is public, so the fetch is a plain HTTPS request with no token. Each network
step (connect, handshake, read) may take 10 seconds, nothing new starts after
20 seconds, and a network failure is retried once. When the
registry cannot be fetched (offline) or is malformed, the last good cached copy
is used, and failing that the built-in `src/clauz3/library_registry.yaml`; a
failed fetch is not retried for five minutes, and a malformed one also warns.
A cached copy more than an hour old is never shown as current: the CLI, the
agent's `libraries` tool and the UI's Libraries page add its age to every
accreditation line, and say when refreshing it failed, for example
`Registry: accredited against clauz3 0.3.1 on 2026-12-10 (from a cached registry
copy 19 hours old; refreshing it failed, so this may be out of date)`.
`clauz3 libraries` and the agent's tool refresh a stale copy before listing;
the Libraries page never waits, but starts a refresh in the background, so the
label clears the next time the page loads.
Accreditation is only displayed: nothing is installed or trusted because of it.
`CLAUZ3_REGISTRY_URL` points at another copy (an `https://` or `file://` URL,
or a path), and `CLAUZ3_REGISTRY_URL=off` uses only the built-in list.

The registry's schema is LinkML (`schema/registry.linkml.yaml` in
clauz3-registry), from which its JSON Schema is generated. clauz3 does not need
either: it checks, in plain Python, the fields it displays (sources, refs and
accreditation status, version and date), so LinkML is never imported here.

Reading the registry fetches one YAML file. Listing never clones or executes
code. Bundled and installed libraries provide their own
[manifests](reference/library-manifests.md); external metadata is cached during
explicit installation or review, after which domain names and descriptions are
searchable too. Installing a private library still requires your Git credentials to have
access to it.

Search with `clauz3 libraries email` or `clauz3 libraries autolabs`. Pin to a
tag, branch, or commit sha for reproducibility:

```bash
clauz3 install gh:normalform-ai/clauz3-tools-autolabs@v0.3.1
clauz3 install gh:normalform-ai/clauz3-tools-autolabs@<sha>
```

## Adding a library to the registry

Open a pull request on
[clauz3-registry](https://github.com/normalform-ai/clauz3-registry) that adds
an entry to its `registry.yaml`; CI accredits it and records the result. Keep
descriptive metadata, domain names, dependencies, and setup requirements in each
library's `cz3tools/<domain>/clauz3.yaml`, not in the registry. Shared
prerequisites may live in an optional source-root `clauz3.yaml` with
`kind: package`; installation snapshots them beside each domain's manifest.

The built-in `src/clauz3/library_registry.yaml` lists the bundled `stdlib:`
sources and an offline fallback for the shared registry; add external
libraries to the shared registry instead.

Legacy libraries without manifests remain installable, with a non-blocking
metadata warning in the CLI and installation review. New entries should provide
domain manifests. The root package manifest is optional, but declaring one
requires a manifest for every domain; malformed metadata is always an error.

## Status and future direction

The registry pins one ref per library and records mechanical accreditation
evidence for it, with library-owned manifests for CLI, UI, and agent discovery.
There is no signing yet, and `clauz3 install` does not yet require an
accredited ref.
[Issue #47](https://github.com/cmungall/agent-deal/issues/47) tracks
the path to a signed/attested install model: a consumer's installed
layer would carry a manifest recording `source: gh:org/repo@<sha>` and
the proof receipt would name the attested version. At that point the
registry can grow a notion of "current pin" per library and serve as a
real distribution surface rather than a directory.

If the registry ever moves beyond hand curation, Google's Agentic Resource
Discovery spec is the candidate discovery layer: a trusted-layer publisher
would advertise its layers from its own domain, and the registry (or
`clauz3 install`) could cross-check a `gh:org/repo` origin against that
catalog. That is evaluated in
[Background](explanation/background.md#agentic-resource-discovery-ard) and
tracked in [issue #86](https://github.com/cmungall/agent-deal/issues/86);
nothing is implemented yet.

The [registry certification proposal](todos/registry-certification.md)
sketches how third parties (agents and humans) could attest to a layer's
correctness and contract vocabulary, and how consumers could require those
attestations.

For the broader bud-off plan that motivates having external trusted-layer
repos at all, see [issue #41](https://github.com/cmungall/agent-deal/issues/41).
