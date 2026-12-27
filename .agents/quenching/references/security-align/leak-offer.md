# The leaked-secrets offer — `/quenching-align`, during Applicability

Not a front: it runs only with the `security` module installed, which is what puts this file here. Read
`leak-check` in `security_read(verb="audit")`:

- **`relaxed`** — run `security_read(verb="leak", all=true, generic_only=true)`. Clean, offer to refuse a
  leak from now on, with
  `config_write(verb="set", key="shared.git.leakCheck", value="block", layer="project")`; with findings,
  name them and leave the warning.
- **`missing`** — name its `details.remedy`.

Both are the person's own choice, never covered by the batch OK, and neither breaks conformant.
