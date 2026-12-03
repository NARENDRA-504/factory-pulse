# FactoryPulse gap review — 26 November 2026

This review inspected the application, setup helpers, readiness checks, existing
release evidence and targeted tests. It is not a claim that every external
service or every screen has passed a new end-to-end run.

## Fixed in this review

- Local connection setup restores the first environment file if writing the
  second fails. Existing bytes are preserved, including BOM and line endings.
  A newly created first file is removed on failure. This is best-effort recovery,
  not a crash-proof transaction across two projects. No actual environment files
  were changed during verification; failure tests use temporary projects.
- Fleet and selected-machine history clear when their account/machine scope
  changes, so the previous selection's chart is not displayed while the next
  request loads. Existing request cancellation guards remain in place.
- The overview clears cached readings when the authenticated user changes.
- The preflight reports LIVE only after observing a new saved reading while
  readings are fresh and delivery is running. A fresh snapshot alone is not
  evidence of ongoing delivery. Use `--observe-seconds 3` for that check.

## Verification

25 targeted tests passed for setup rollback, preview/idempotency, deployment
configuration, finite demo controls and readiness-state classification.
Frontend compilation and service readiness are separate checks. Check the
current run result rather than relying on an earlier dated release report.

## Remaining evidence and configuration

- Physical microphone/speaker and conversational voice acceptance needs the
  user's actual device; automated voice checks do not establish that result.
- Site-specific SOPs need approved equipment procedures and sign-off. Training
  drafts must not be promoted to approved instructions without that evidence.
- Real-machine labeled failure data and acceptable critical-event performance
  remain required before activating the advisory ML model for automatic alerts.
- Independent Power BI refreshed-model parity and any gateway/cloud embedding
  remain separate from app-native charts and the previous Desktop refresh.
- Public hosting is deferred by the user. Local operation does not establish
  public TLS, hosted recovery or hosted load-test acceptance.

No accounts, passwords, schema privileges, live readings or Simulator source were
changed by these fixes. Generation is not started merely to make charts move.
