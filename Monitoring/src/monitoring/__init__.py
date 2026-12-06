"""The monitor workflow's code (#163, #169, ADR-037): grading, drift, the monitoring output and its Cloud
Monitoring points, the decide stub that #170 replaces, the retrain dispatch decision, and the Slack message.
Every step but notify reads a local copy of the data bucket's layout (docs/contracts/README.md), which the
workflow downloads, and calls no service. notify runs on the runner, reads only the plan, and posts to Slack."""
