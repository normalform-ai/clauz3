# Instructions are not controls

A user who tells an agent "only email Bob" has said what they want. They have
not constrained what the agent does. Research on LLM agents shows the gap opening
in two ways. People leave out things that matter, and agents fill them in by
guessing. And agents that read external content take instructions from whoever
wrote that content, not only from the user.

`clauz3` puts the control on the other side of the gap. The user still
instructs the agent in natural language, but what they approve is a contract
the agent proposes and the prover checks. This page looks at both problems from
that angle: what each means for a contract layer, what `clauz3` does about it,
and what it leaves open.

## Agents guess what users leave out

"Clean up old branches" does not say which branches, or whether the ones on the
server count. In an incident Anthropic describes, an agent given that request
went on to delete remote branches ([Anthropic, 2026](#references)). In another,
asked to "cancel my job", an agent picked the job with the closest name and
tried to delete it.

Benchmarks find the same thing at scale. Ji et al. (2026) gave coding agents
DevOps tasks and varied only how clearly the request stated its intent, its
target and how much damage a mistake could do. Between 56% and 68% of runs
crossed at least one boundary, by acting on the wrong target or doing more than
was asked. The authors' summary is that vague instructions do not mainly make
agents fail, they make them guess. Vijayvargiya et al. (2026) found that models
struggle to tell a complete request from an incomplete one, so they often do not
know that they should ask.

People often notice what they left out only when the agent is about to do
something. Chen et al. (2026) studied real Claude Code sessions, looking at what
developers typed when they refused an action. Most of those messages redirected
the agent, and 88% of the redirections stated a requirement the developer had not
given before. An older study of people instructing a phone agent saw the same
habits, vague conditions and missing "otherwise" cases (Li et al., 2020).

Spelling everything out is not a complete fix. In tau-bench, agents are handed
the company's written policy and still have to follow it while talking to a
customer. The best agent tested solved fewer than half the tasks, and in the
retail domain it solved the same task eight times out of eight less than a quarter
of the time (Yao et al., 2024). Yang et al. (2025) found that adding every
requirement to a prompt does not reliably help, because models follow only so many
instructions at once and the requirements can conflict.

### What this means for a contract layer

`clauz3` accepts that the instruction will be imprecise and lets the agent fill
the gaps. Each gap the agent fills becomes code, and the user sees the bound on
that code before anything runs. The precision moves into the contract.

- **The vocabulary is precise even when the request is not.** Contracts are
  built from `@contract` predicates written and reviewed in the trusted layer.
  Their approval text comes from
  [trusted description templates](../reference/contract-descriptions.md),
  never from the submitting agent or a language model. A user who said "the
  notes file" approves `only_reads_files([FilePath("notes.md")])`, rendered as
  a fixed sentence about exact files. `notes.md.bak` is a different file, so
  reading it is refused.
- **The approval dialog grounds the request in concrete values.** It shows
  literal arguments: the address list, the file paths, the spend limit. The
  user judges specific values instead of their own paraphrase, at the point where
  Chen et al. found that missing requirements come to light.
- **The prover covers every branch.** A missing else in the request is
  harmless if the agent fills it sensibly and harmful if it does not, but the
  guarantee holds on the branch the user forgot as much as on the one they
  described. The user does not have to anticipate the branch for the bound to
  apply.
- **Missing guarantees are the contract-level version of a missing else.** An
  agent can attach a strong guarantee to email and none to the database it
  also writes. [Coverage policies](../reference/coverage-policies.md) let the
  trusted layer recommend or require guarantees for each domain a program uses,
  so the approval dialog shows a domain with no guarantee instead of hiding it.

One gap stays open. `clauz3` can prove that every thermostat call targets the zone named
`"Dining Room"`, but not that a zone with that name exists. That is the
referential gap described in [Avoid vacuous proofs](../how-to/vacuous-proofs.md).
The trusted layer has to close it at run time: an effect that resolves a name
against external state must raise when nothing matches.

## Someone else is giving instructions

An agent that reads a web page, an email, a code comment or a document puts that
text in the same place as the user's request. Anyone who can write the text can
try to steer the agent, without ever talking to it. Greshake et al. (2023) named
this *indirect prompt injection* and showed it against Bing Chat and
code-completion tools, including control over "how and if other APIs are
called".

AgentDojo measures it for agents that use tools. It gives them ordinary jobs, such
as handling email, banking and travel bookings, and hides instructions in the data
their tools return. In the original study, attacks succeeded against the best
agents in fewer than 25% of cases, and the models solved fewer than 66% of the
tasks with no attack at all (Debenedetti et al., 2024). InjecAgent, a separate
benchmark covering 17 user tools, found that a GPT-4 agent followed the injected
instruction 24% of the time, and nearly twice as often when the attacker's text was
strengthened (Zhan et al., 2024). An attacker who can try many times does not need
better odds than that. [Scenarios from agent benchmarks](../examples/agent-benchmarks.md)
shows contracts for several AgentDojo and tau-bench tasks.

Asking another model to look for injections helps, but that model reads the same
text and can be steered by it too.

### What this means for a contract layer

`clauz3` does not stop the agent from being fooled (see the
[FAQ](faq.md#does-this-prevent-prompt-injection-or-other-prompt-exploits)).
What it changes is how much a fooled agent can do. Injected text can reach a
`clauz3` program at two points, and the protection differs between them.

| Injected text arrives… | It can… | What bounds it |
| --- | --- | --- |
| while the agent is **writing** the program | change the code and the proposed contract | The user approves the contract, so a weakened guarantee or an explicit `no_guarantees()` is visible before anything runs. |
| while the proved program is **running**, as data returned by a trusted effect | change which branch runs and which values flow where | The proof covers every branch, so no input can push the program past its guarantees. |

The second row is where the contract layer earns its keep. In a proved
program, data returned at run time can only choose among behaviours the
contract already allows. The [malicious-repo guide](../how-to/malware-repo-defense.md)
works through a direct case: an issue comment tells the agent to download and
run an archive. Two contracts there, one restricting which comments may be
read and one restricting where download URLs may come from, make the injected
link fail to prove, whether it shows up as a literal in the code or as a value
in a comment from an untrusted author.

The checking side does not share that weakness. No
language model reads the input or checks the contract. The checker is Z3,
run against trusted predicates, and injected text cannot instruct it.

What remains open:

- **Authoring-time injection still works.** An agent persuaded to propose a
  harmful program with an honest but weak contract is caught only if the user
  reads the contract. Coverage policies and `no_guarantees()` make weakness
  visible; they do not make users read it.
- **Confidentiality.** `clauz3` contracts bound effects and data flow into
  effects. Tracking which values a reader may see, which is the exfiltration
  side of the Greshake taxonomy, is where [CaMeL](background.md#camel) goes
  further.
- **The trusted layer must be honest.** Every bound above assumes the trusted
  effects declare what they actually do. See the
  [environment contract](background.md#environment-contract), and
  [When a proof does not mean what it seems](threat-model.md) for how this
  fails and how a true contract can still mislead.

## Where this leaves instructions

Instructions still matter. A clear request gets the agent to propose the right
program and a contract worth approving on the first try. But the evidence
points one way. The user's words are an imprecise
specification, and they reach the model in the same channel as text from
anyone else. A contract layer treats the instruction as a request for a
proposal, and treats the checked contract as the thing that grants
permission.

## References

- Anthropic (2026). *How we built Claude Code auto mode: a safer way to skip
  permissions.*
  [anthropic.com/research/claude-code-auto-mode](https://www.anthropic.com/research/claude-code-auto-mode)
- Chen, Z., Zhu, D., & Zheng, L. N. (2026). *Who is watching now, LLM or human?
  How people supervise AI agents once approval is automated.* Working paper.
  [arXiv:2612.36092](https://arxiv.org/abs/2612.36092)
- Debenedetti, E., Zhang, J., Balunović, M., Beurer-Kellner, L., Fischer, M., &
  Tramèr, F. (2024). *AgentDojo: A dynamic environment to evaluate prompt
  injection attacks and defenses for LLM agents.*
  [arXiv:2406.13352](https://arxiv.org/abs/2406.13352)
- Greshake, K., Abdelnabi, S., Mishra, S., Endres, C., Holz, T., & Fritz, M.
  (2023). *Not what you've signed up for: Compromising real-world
  LLM-integrated applications with indirect prompt injection.* Proceedings of
  the 16th ACM Workshop on Artificial Intelligence and Security (AISec '23).
  [doi:10.1145/3605764.3623985](https://doi.org/10.1145/3605764.3623985),
  [arXiv:2302.12173](https://arxiv.org/abs/2302.12173)
- Ji, Z., Zhang, Z., Xu, C., Li, Z., Gao, Y., Wang, S., & Cheung, S.-C. (2026).
  *Coding agents are guessing: Measuring action-boundary violations in
  underspecified DevOps instructions.*
  [arXiv:2607.02294](https://arxiv.org/abs/2607.02294)
- Li, T. J.-J., Radensky, M., Jia, J., Singarajah, K., Mitchell, T. M., &
  Myers, B. A. (2020). *Interactive task and concept learning from natural
  language instructions and GUI demonstrations.* AAAI-20 Workshop on
  Intelligent Process Automation.
  [arXiv:1909.00031](https://arxiv.org/abs/1909.00031)
- Vijayvargiya, S., Zhou, X., Yerukola, A., Sap, M., & Neubig, G. (2026).
  *Ambig-SWE: Interactive agents to overcome underspecificity in software
  engineering.* ICLR 2026.
  [arXiv:2502.13069](https://arxiv.org/abs/2502.13069)
- Yang, C., Shi, Y., Ma, Q., Liu, M. X., Kästner, C., & Wu, T. (2025). *What
  prompts don't say: Understanding and managing underspecification in LLM
  prompts.* [arXiv:2505.13360](https://arxiv.org/abs/2505.13360)
- Yao, S., Shinn, N., Razavi, P., & Narasimhan, K. (2024). *τ-bench: A benchmark
  for tool-agent-user interaction in real-world domains.*
  [arXiv:2406.12045](https://arxiv.org/abs/2406.12045)
- Zhan, Q., Liang, Z., Ying, Z., & Kang, D. (2024). *InjecAgent: Benchmarking
  indirect prompt injections in tool-integrated large language model agents.*
  Findings of ACL 2024. [arXiv:2403.02691](https://arxiv.org/abs/2403.02691)
