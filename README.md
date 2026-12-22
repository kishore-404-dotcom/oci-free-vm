# OCI Always Free A1 VM Auto-Claim Workflow

GitHub Actions workflow that retries Oracle Cloud's `LaunchInstance` API for an Always Free ARM instance (`VM.Standard.A1.Flex`, 2 OCPU / 12 GB RAM) every ~45 seconds across configured availability domains until a slot opens up.

- All account credentials, OCIDs, and notification topics are stored strictly in **GitHub Actions Secrets** (never in repository files or public logs).
- Checks for an existing `VM.Standard.A1.Flex` instance at the start of every run to prevent duplicates.
- Sends an alert via OCI Notifications (and opens a GitHub Issue) when provisioned, then automatically disables the scheduled workflow.

## Required GitHub Secrets
- `OCI_USER_OCID`
- `OCI_TENANCY_OCID`
- `OCI_FINGERPRINT`
- `OCI_PRIVATE_KEY`
- `OCI_SUBNET_ID`
- `OCI_IMAGE_ID`
- `OCI_SSH_PUBLIC_KEY`
- `OCI_AVAILABILITY_DOMAINS` (comma-separated)

## Optional Notification Secrets
- `OCI_ONS_TOPIC_ID` & `OCI_ONS_ENDPOINT` (Oracle Cloud native email notifications)
- `SMTP_EMAIL`, `SMTP_APP_PASSWORD`, `NOTIFY_EMAIL` (optional Gmail SMTP)
