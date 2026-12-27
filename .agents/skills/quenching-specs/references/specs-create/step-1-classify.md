# /quenching-specs create — step 1, classify the input and its level

**Prose** → the sentence path. **A path to an existing `.md`**, an explicit ask to convert a plan,
or a plan already developed in this session — including the contents of `<proposed_plan>` — → the
plan-source path. Use the complete plan available in the conversation as the source; it does not
need an intermediate file. With no argument and no identifiable plan in the conversation, ask what
to capture. Never search plan directories automatically for a candidate.

**The level is the request's own words**, in any language:

| The request asks for | Captured as |
| --- | --- |
| an epic ("épico") | `level="epic"`, no task of its own; the stories it names become members |
| a feature ("funcionalidade") | the feature and the stories the input names; with none named, one spec that reads as a story until one is linked |
| a story ("história", "US", "user story", a "tarefa" meaning one), or nothing | one story |

A plan with separate deliveries, not asked as a feature or epic, is captured whole and **offered**
split on the closing screen.
