# ADR-049: Project 2 admins get the metrics scope link role for the Cloud Monitoring dashboard

- Status: proposed
- Date: 2026-12-06
- Owner: Kirtan10
- Phase: deploy
- Amends ADR-036: `project_admins` also hold `roles/monitoring.metricsScopesAdmin`, and its "Deployment ends" duty drops three roles, in the order below. Only ADR-036's status line changes, to point here.

## Context

#171 (D17) puts the Cloud Monitoring dashboard and the Cloud Run alert policy in project 1, and they read project 2's metrics. For that, project 1's config adds project 2 to project 1's metrics scope (`google_monitoring_monitored_project.project_2` in `Deployment/terraform/monitoring.tf`). Creating or deleting that link needs `monitoring.metricsScopes.link` in both projects.

Editor does not hold it. On 2026-12-05 Prit's account held it in project 1 but not in project 2 (his comment on #218), so project 1's apply cannot create the link until project 2 grants it.

ADR-036's "Revisit when" covers IAM on another resource type in project 2. This is a monitoring permission, not IAM on a resource, and it adds a role to drop when Deployment ends, so it is a new decision (CONTRIBUTING, "Changing an accepted ADR").

## Decision

Add `roles/monitoring.metricsScopesAdmin` to `admin_roles` in `Deployment/terraform-project2/iam.tf`, granted to every member of `project_admins` through Terraform like the rest of ADR-030 and ADR-036.

Checked with `gcloud iam roles describe` on 2026-12-05: the role holds only `monitoring.metricsScopes.link`, `resourcemanager.projects.get` and `resourcemanager.projects.list`, so over Editor it adds the link alone. Prit confirmed this on #222 with `comm` against `roles/editor`.

The role's launch stage is Beta. If Google withdraws it, `roles/monitoring.admin` replaces it in a reviewed PR.

Order: Kirtan, the project 2 owner, applies project 2 first, then Prit applies project 1, which creates the link. In the other order, project 1's apply fails at the link with a permission error naming `monitoring.metricsScopes.link` and is run again after project 2's.

## Alternatives considered
| Option | Cost | Effort | Failure behavior |
|---|---|---|---|
| `roles/monitoring.admin` | None | Low | Over Editor it adds six more permissions besides the link: tag bindings on alert policies and dashboards, notification channel verification codes, and `stackdriver.projects.edit` |
| A custom role with only `monitoring.metricsScopes.link` | None | Medium | Creating it needs `iam.roles.create`, which no role of the project 2 admins holds (ADR-036), and adds a role id held 37 days after a destroy |
| The project 2 owner applies project 1's link | None | Medium | Project 1's applies are Prit's; the link would be applied by someone other than the person who applies and debugs that config |
| No link: the dashboard reads project 1's metrics only | None | Low | The dashboard and the Cloud Run alert policy lose the serving and agent services, which run in project 2 |

## Consequences

- A member of `project_admins` can add project 2 to, or remove it from, any metrics scope where they also hold the link permission. It adds no write access to project 2's resources.
- Cost: none; IAM grants are free.
- Teardown, in this order: first remove project 1's link (`google_monitoring_monitored_project.project_2`, or project 1's full teardown), then remove the role from `admin_roles` and apply project 2. Removing the link needs the role in project 2 too, so if the role goes first, project 1's destroy of the link fails with the same permission error. A full project 2 destroy also removes the grant, so it comes after project 1's link is gone.

## Revisit when

- Deployment ends: drop the three roles back to ADR-030's pair (ADR-036's two and this one), after project 1's link is removed.
- Google withdraws the Beta role: grant `roles/monitoring.admin` instead.
- #171 drops the link, for example by moving the dashboard to project 2: remove the role, after the link.
