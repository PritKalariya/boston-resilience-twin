"""The monitor workflow's code (#163, ADR-037): the retrain dispatch decision, the grade, drift and decide
stubs that #169 and #170 replace, and the Slack message. Everything reads a local copy of the data bucket's
layout (docs/contracts/README.md), which the workflow downloads; nothing here calls Google Cloud or GitHub."""
