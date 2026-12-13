-- 047_summary_promote_version — the owner's role may renumber a summary version (holetz/eclume#564).
--
-- Switching a recording back to an agenda type whose automatic summary is already done promotes that
-- summary to the next `version`, with no new generation. The change runs under the owner's role, which
-- could only SELECT, INSERT and DELETE `summaries`; the grant is the single column, so the content,
-- status and every other field stay immutable for it. The `summaries_own` policy still bounds the rows.
GRANT UPDATE (version) ON summaries TO eclume_app;
