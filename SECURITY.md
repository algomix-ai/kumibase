# Security

Use a private working directory, restrict filesystem permissions and back up SQLite consistently, including WAL changes. Use a fresh, dedicated database for a demo. Demo reset replaces its entire contents.

Keep the server on loopback. All clients reaching workspace routes can read and edit records. Operator roles simulate transitions only. For external forms, expose only the form page, scoped form API and static assets through a separately secured HTTPS proxy. Protect workspace routes with independent authentication and authorization. Suppress URL logging at every proxy and monitoring layer. Form URLs contain bearer secrets. Revoke compromised links immediately.

Never put real personal data, credentials or company documents into a shared demo. Only enable optional external inference for approved inputs and endpoints. Review evidence and calculated values before approval.

Report vulnerabilities privately to support@algomix.jp with a version and synthetic reproduction. Omit tokens, keys, databases and production records.
