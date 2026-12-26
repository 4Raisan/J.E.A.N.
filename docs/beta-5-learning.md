# Beta 5 learning and memory

Dreaming consolidates observations and explicit corrections. A skill or playbook
receives credit only for a stored task with a proven successful outcome. Each
task can contribute once to each evidence table. Similar tags or adjacent
timestamps do not establish a recovery. Browser goals require a fresh result
check for supported field, link and search/filter outcomes. Ambiguous goals
remain unverified.

## Existing databases

Schema 9 preserves original notes, episodes, links, skills and playbooks.
Unsupported legacy recovery links and their associated notes and skills are
quarantined from automatic recall. Original skill and playbook scores are
retained in `legacy_learning_scores`. Legacy skills need new verified evidence
before automatic reuse. Explicit user facts remain intact.

The migration runs on first opening a schema 8 database with the new build.
Older builds cannot open schema 9. Back up the database with SQLite's backup
API before upgrading and retain a matching executable for restoration. The
migration does not infer which personal statements are true.

## Verification

Run `cargo test --locked -p jean-store -p jean-core -p jean-browser --lib`
and `cargo test --locked -p jean-cli --bin jean`. Run the browser integration
tests with `cargo test --locked -p jean-core --test browser_live interactive_web_goal -- --nocapture`.
The browser learning regression uses a real local browser and a scripted model
that responds to the presence of a skill hint. It verifies the result on a
changed target. The learning regression uses synthetic proven tasks and changed
targets. It
checks correction recall, unrelated failures, duplicate evidence and repeated
dream cycles. Live model performance and general task success rates require a
separate evaluation.
