"""The monitor workflow's code (#163, ADR-037): the retrain dispatch decision, the grade, drift and decide
stubs that #169 and #170 replace, and the Slack message. The plan and the stubs read a local copy of the data
bucket's layout (docs/contracts/README.md), which the workflow downloads, and call no service. The one
exception is notify, which runs on the runner, reads only the plan, and posts to Slack."""
