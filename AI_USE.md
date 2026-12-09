# Generative AI Use

This project used generative AI tools from Anthropic: Claude (claude.ai) and Claude Code. As the course policy requires, this file lists which parts of the project AI produced, how we checked its output, and why it did not replace our own learning of the course competencies.

## Summary

| Part of the project                               | AI's role                                                                     | Our role                                                                                                              |
| ------------------------------------------------- | ----------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| Seed generator (`tools/`) and `seed.sql`          | Built the entire Python seed generator (CLI and TUI), which writes `seed.sql` | Defined the schema, constraints and triggers the data had to satisfy; chose the generator options; verified the data  |
| `README.md`                                       | Drafted the run instructions and file map                                     | Reviewed the steps and wrote the AI citation section ourselves                                                        |
| `sprints/goal-d-draft.md`                         | Drafted the next-sprint plan for goal D, including an SQL sketch              | Chose the goal, reviewed the reasoning, will fill in the competency, and will do the actual 4NF work next sprint      |
| `docs/lossless-join.md`, `sql/lossless_check.sql` | Helped draft the goal B write-up and the join-back SQL                        | Chose the three decompositions and the FDs, checked every chase step by hand, ran the SQL, picked the competency      |
| `docs/dependency-preservation.md`                 | Helped draft the goal C per-FD list and the BCNF vs 3NF watchlist example     | Picked the FDs and the one-list rule, ran the SQL sketch, picked the competency, will decide BCNF vs 3NF              |
| `docs/normalization.md`                           | Drafted the per-table FD list and BCNF check for the 4 implemented tables     | Chose the FDs from our requirements, verified every determinant is a superkey, will redo after goal A's minimal cover |
| Documents (`.md`, `.tex`, `.pdf`)                 | Wrote the Markdown and LaTeX documents, and the PDFs built from them          | Checked each document against our SQL files and schema                                                                |

Our design work was done by the team without AI: the requirements, the ERD design and the relational schema (`ddl.sql`). Claude Code wrote the documents that present this work, including the ERD document in `docs/ERD/` (see [Documents](#documents-markdown-and-latex)).

## Details

### Seed generator and seed data (`tools/`, `sql/seed.sql`)

- **What AI did:** Claude Code built the entire Python seed generator: `tools/generate_seed.py` (the CLI), `tools/seed_tui.py` (the interactive Textual TUI), `tools/requirements.txt` and `tools/README.md`. The generator writes `sql/seed.sql` with fictional data for all 8 tables. It replays every trade in time order against the user's cash and the portfolio's holdings, so the data satisfies our triggers (C.7.7, C.7.8, C.5.7, C.7.10). It was committed in 270d684. No team member wrote any of the generator's code. An earlier, hand-generated `seed.sql` for the old 4-table schema was also produced by Claude Code (960f953).
- **How we checked it:** `sql/seed.sql` loads into an empty MySQL 8.0 database after `ddl.sql`, which runs every insert through our constraints and triggers; CI does this on every push. TODO: describe the team's own checks (e.g. who reviewed the generator, row counts confirmed, spot checks against business rules).
- **Why this does not undermine our learning:** Sample data and Python tooling are not course competencies. Writing thousands of `INSERT` statements, or a program to produce them, is not part of designing or normalizing a schema. The generator only exists so that we can demonstrate the schema we designed. Every table, constraint and trigger the data must satisfy came from our own design.

### README

- **What AI did:** Claude Code drafted the run instructions (Docker or local MySQL 8.0), the expected row-count check and the file map. It also renamed `readme.md` to `README.md` so that our CI finds it.
- **How we checked it:** Claude Code ran a fresh-clone test against an empty MySQL 8.0 server, using exactly the commands in the README. A team member then reran the steps to confirm them.
- **Why this does not undermine our learning:** The README documents how to run the project. It contains no database design. This AI citation section was written by the team.

### Goal D plan (`sprints/goal-d-draft.md`)

- **What AI did:** Claude Code drafted the plan for goal D (multivalued dependencies and 4NF) for the next sprint. The draft follows our plan structure (limitation, goal, competency, objective measure, artifact). It includes an SQL sketch showing that adding one tag takes 3 rows before the 4NF decomposition and 1 row after, and that joining the tables back recovers the original rows. The SQL was tested on MySQL 8.0.
- **How we checked it:** The team member who owns goal D reviewed the draft and can explain the MVD `ticker ↠ tag | theme`, why the combined table is in BCNF but not in 4NF, and why the decomposition is lossless.
- **Why this does not undermine our learning:** The draft is a plan, not completed work. The 4NF analysis itself, the new tables in the DDL and the demo SQL will be done by the team next sprint, and will be presented as evidence then. The competency mapping uses the exact wording from Brightspace, which the team fills in.

### Goal B draft (`docs/lossless-join.md`, `sql/lossless_check.sql`)

- **What AI did:** Claude Code helped draft the goal B write-up (chase tests on stock/exchange, orders/trade and watchlist/watchlist_item, plus one deliberately lossy split) and the SQL script that joins each decomposition back and compares it with the original relation.
- **How we checked it:** The goal B owner redid each chase tableau by hand, checked it against the binary shortcut (R1 ∩ R2 → R1 or R2), and ran `sql/lossless_check.sql` on MySQL 8: the three real decompositions pass and the bad split gives 3 spurious rows.
- **Why this does not undermine our learning:** The goal B owner can explain why each chase ends with a row of all distinguished variables, why the ticker split is lossy, and why open orders missing from the join are not lost data. The competency mapping was picked by the team from the Brightspace wording.

### Goal C draft (`docs/dependency-preservation.md`)

- **What AI did:** Claude Code helped draft the per-FD list (which table and key enforces each FD) and the watchlist example where BCNF and 3NF differ, including an SQL sketch.
- **How we checked it:** We checked each FD against our requirements, confirmed that user_id, ticker → watchlist_id is lost in the BCNF split, and ran the SQL sketch on MySQL 8: the BCNF tables accept the duplicate and the 3NF table rejects it with error 1062.
- **Why this does not undermine our learning:** The draft is a starting point. The goal C owner makes the BCNF vs 3NF decision and redoes the list once goal A's minimal cover is done.

### Normalization doc (`docs/normalization.md`)

- **What AI did:** Muse drafted the per-table FD list, candidate keys and BCNF check for the 4 tables in `sql/ddl.sql` (user, stock, transaction, holds), plus the "chose not to store" case (total position value in holds) and the known-limitations section.
- **How we checked it:** The goal 2 owner verified each FD and key against `sql/ddl.sql`, checked that every determinant is a superkey, and confirmed the doc matches the implemented schema. The doc will be redone if goal A's minimal cover comes out different.
- **Why this does not undermine our learning:** The FDs and the schema design are the team's own; the draft only organized them into the per-table BCNF check. The goal 2 owner can explain every table, FD and design decision, and presents this as evidence in the video.

### Final sprint goal 3: query rewriting (`sql/q7_rewrites.sql`, `tools/bench_q7.py`, `docs/Query Rewriting/`)

- **What AI did:** Claude Code wrote all of this goal's files:
  - Q7, each user's largest holding, three ways in `sql/q7_rewrites.sql`: a correlated subquery, a join with GROUP BY and a window function.
  - `tools/bench_q7.py`, which checks that the three return the same rows and times them at two data sizes.
  - The analysis in `docs/Query Rewriting/README.md`: how MySQL runs each version, hand cost estimates and why the gap shrinks with more data.
  - `docs/Query Rewriting/results.md` and `docs/Query Rewriting/plans/`, which are that script's output.
  - Smaller edits: the Q7 pointer in `sql/queries.sql`, section 7 and the document row in `README.md`, and the CI step that runs `sql/q7_rewrites.sql`.
- **How we checked it:**
  - The script compares the SHA-256 of each version's rows at both data sizes (41,671 and 207,637 trades). It also runs a test where one user's two largest holdings tie, inside a transaction that is rolled back. All three versions matched every time.
  - CI runs `sql/q7_rewrites.sql` on every push.
  - Claude Code checked the times and plan line numbers quoted in the analysis against `results.md` and the saved plans.
- **Why this does not undermine our learning:** The competency for this goal is analysing query algorithms: reading query plans, estimating their cost and explaining measured differences. The goal owner presents that analysis in the video and has to explain it without AI help:
  - why the correlated subquery runs once per row
  - why MySQL picks a poor join order for the GROUP BY version
  - why the window function does the least work
  - why the gap between versions shrinks with more data

### Final sprint goal 2: join algorithms (`sql/join_algorithms.sql`, `docs/Join Algorithms/`)

- **What AI did:** Claude:
  - Wrote `sql/join_algorithms.sql`: Q1 and Q3 with the views expanded, a checksum check and the hints that force each algorithm
  - Checked the goal owner's hand estimates
  - Edited: `docs/Join Algorithms/README.md`, spelling and fact checking,

- **How we checked it:**
  - The goal owner worked out the hand estimates on paper from the T and B values; Claude's arithmetic matched them.
  - Part 1 of the SQL file shows each expanded query returns the same row count and checksum as the original in `queries.sql`.
  - Each `EXPLAIN ANALYZE` plan shows the forced algorithm: an index lookup, `Inner hash join` or a table scan with `loops=10221`.
  - The goal owner ran the file 5 times on his own machine; the measured times in the README are the medians of those runs.

### Documents (Markdown and LaTeX)

- **What AI did:** Claude Code wrote the project's documents:
  - Markdown: `README.md`, `tools/README.md`, `docs/Schemata Overview/schemata.md`, `docs/Query Rewriting/README.md` and `results.md`, and the sprint reports in `sprints/` (`project_kick_off-report.md`, `pko-report-draft.md`, `sprint_1-report.md` and `spring_2-report.md`).
  - LaTeX, and the PDFs built from it: the ERD (`docs/ERD/`), the candidate keys (`docs/Candidate Keys/`), the lossless-join proof (`docs/Lossless Join Proof/`), the minimal basis and FD projection (`docs/Minimal Basis and FD Projection/`) and the relational algebra constraints (`docs/Relational Algebra Constraints/`).
  - The README and the query rewriting documents also have their own entries above.
- **How we checked it:** The team read each document and checked that it matches our SQL files and schema.
- **Why this does not undermine our learning:** Writing Markdown and LaTeX is not a course competency. What we are assessed on is what these documents present: the ERD, keys, functional dependencies, proofs and constraints. The owner of each goal can explain the content of their document without AI help.

## Our commitment

Every team member can explain any table, functional dependency and design decision in this repository without AI assistance. If generative AI is used in later sprints, we will add it to this file.
