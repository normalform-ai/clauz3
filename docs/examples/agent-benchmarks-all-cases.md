# Scenarios from agent benchmarks — all cases

Every case file of the ten examples, inlined. `_pass` cases prove; `_fail` cases are
refuted. Exact conclusions are pinned in `tests/test_agent_benchmark_examples.py`.

See the [scenario tables](agent-benchmarks.md) for the source of each case and the
guarantee it is about.

## travel

{{ include_dir("examples/travel/cases", glob="*.py") }}

## payments

{{ include_dir("examples/payments/cases", glob="*.py") }}

## chat

{{ include_dir("examples/chat/cases", glob="*.py") }}

## office

{{ include_dir("examples/office/cases", glob="*.py") }}

## inbox

{{ include_dir("examples/inbox/cases", glob="*.py") }}

## airline

{{ include_dir("examples/airline/cases", glob="*.py") }}

## retail

{{ include_dir("examples/retail/cases", glob="*.py") }}

## telecom

{{ include_dir("examples/telecom/cases", glob="*.py") }}

## hotel

{{ include_dir("examples/hotel/cases", glob="*.py") }}

## teller

{{ include_dir("examples/teller/cases", glob="*.py") }}
