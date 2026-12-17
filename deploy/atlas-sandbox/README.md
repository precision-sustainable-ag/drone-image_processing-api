# Private Atlas multi-flight sandbox

This separate development launcher uses the bounded publication-aware API
catalog and existing internal tiler. It does not change the atlas-demo
launcher, existing v5 OOD templates, v5 tag, publication data, or database records.
Loopback is the default. The separate OOD template explicitly opts into a
browser-facing API listener for an approved temporary demonstration.

## Prerequisites and private scope

Use an active Atlas development allocation, the existing Apptainer module
and Python 3.11/3.14 images and venvs. Verify the API, frontend and tiler
source revisions and existing frontend build before starting. Test from a
separate API worktree so the v5 deployment checkout is not switched.

Create an operator-owned directory at
~/.config/drone-data-viewer/atlas-sandbox (mode 0700) and scope.json (mode
0600). The JSON contains exactly these keys:

    {
      "project_root": "/absolute/project/root",
      "frontend_dir": "/absolute/frontend/build",
      "tiler_dir": "/absolute/tiler/checkout",
      "organization_id": "<approved canonical organization UUID>",
      "flight_jobs": {
        "<approved canonical flight UUID>": "<ODM job ID>",
        "<second approved canonical flight UUID>": "<ODM job ID>"
      }
    }

Replace placeholders privately with the two explicitly approved sandbox
fixtures only. Paths must be canonical absolute directories. Do not commit
the operator's file or fixture identities. The launcher validates the
configuration shape, not institutional entitlement. It uses the existing
private App 1 atlas-sandbox/secrets.env credential file only in the API
child, and does not pass the database credential to the tiler.

## Start and verify

In the separate API worktree:

    bash -n deploy/atlas-sandbox/run-viewer.sh
    bash deploy/atlas-sandbox/run-viewer.sh <unused-port>

Keep the launcher running in the foreground during smoke checks. It
creates a private per-session directory containing service logs and a
random password file (username viewer). It generates a distinct internal
tiler bearer token and does not create invitations in loopback mode. Do not print or
publish either credential or copy private logs into issues without review.

The launcher checks allocation membership, configuration, both scoped
read-only mounts, process liveness and bounded HTTP startup responses.
These are preliminary checks, not proof of successful authentication,
database connectivity, or catalog readiness. In a second shell on the
same allocated node, verify both listeners are loopback-only, unauthenticated
catalog requests fail, authenticated ping reports atlas-sandbox, the catalog
contains exactly the two approved fixture identities, and the legacy flight
is excluded. Use the session password privately and do not expose it in
command-line arguments, logs, or terminal output. Verify selected-flight
metadata and raster access through the API before considering browser
testing. The secure browser cookie is not intended for plain HTTP browsing;
a local smoke client may explicitly send the cookie on the loopback test.

Stop with Ctrl-C in the launch shell. Both services are supervised together;
normal cleanup stops them, removes the password and any invitation file, and removes empty
storage placeholders, while retaining private logs. Verify listeners are
gone. An interrupted or killed allocation may leave private session files;
do not recursively delete unexpected contents or touch publication paths.
No changes to v5 are required for rollback.

## Scope and limitations

Each container receives a private configured storage view with exactly the
two approved flight directories bound read-only. No raster copies are made.
Existing automatic project mounts may still expose original filesystem
paths to the processes. This is application-level defense in depth, not
OS confinement. Loopback is shared among users of a compute node, not a
per-user network boundary. The tiler still relies on its bearer token and
organization scope; the API enforces the flight/job scope and publication
readiness. Local configuration and password possession do not constitute
SCINet identity or institutional authorization. Port selection and initial
HTTP response checks do not eliminate bind races; authenticated smoke
checks and listener verification are necessary.

## Temporary OOD demonstration (explicit operator approval required)

Use only the two approved fixtures and the existing HTTPS Atlas OOD route.
From the separate sandbox checkout, create the operator-owned link
`~/.config/drone-data-viewer/atlas-sandbox/checkout` to that checkout (do not
overwrite an existing link). Install the directory
`ondemand/drone-data-viewer-sandbox` from this runbook's directory into
`~/ondemand/dev/` as a separate app; leave the v5 app untouched. Select the
approved development partition, project account and one slot.

The new template invokes `run-viewer.sh <port> --ood`, binding only the API
on 0.0.0.0 as in the v5 pattern. The tiler remains loopback-only. Sign in only via the HTTPS OOD Connect
link or the private invitation described below. The manual password remains
available to the operator. Verify anonymous catalog
requests are denied, exactly the two approved flights appear after sign-in,
and either flight can be selected, rendered, analyzed and exported. Stop the
session after the demonstration and verify cleanup. Rollback is to stop the
session and remove only the separate development app and its checkout link.

The API listener may be directly reachable by other users; the application
password gate does not prove network or SCINet identity isolation. Do not
use direct HTTP for browser sign-in or assume OOD isolation. This mode does
not establish approval for broader access or production. No ODM processing
or scheduling is required.

## Private demonstration invitations

OOD mode generates a separate random 256-bit invitation credential in the
owner-private `invite-<short-host>-<port>` file (path in the job output), expiring four
hours after generation or when the allocation ends, whichever comes first.
The launcher removes the file on normal cleanup. Loopback mode does not
create one. The sandbox uses separate invitation environment variables and
retains the existing v5 invitation endpoint and session-cookie behavior.

The per-user OOD dashboard reads the owner-private credential and adds it
as a fragment to the normal Connect button. The operator clicks Connect
without entering a separate application username or password. Share the
Connect link privately only with already authorized SCINet recipients.
The launcher refuses to overwrite an existing credential file; after an
abrupt termination, inspect any stale file before removing it.
The fragment is removed and submitted in a same-origin POST. The dashboard
must run under the launcher owner's identity and have access to the private
configuration directory; otherwise it displays no connection link. Successful
redemption produces a Secure, HttpOnly, SameSite=Strict session cookie
with server-enforced expiry. Manual password login remains available.

Recipients must have their own SCINet account and sign in to SCINet OOD
before opening the link. Cross-user OOD access is not established by this
feature. The reusable link is a bearer credential: anyone who possesses it
and can reach the endpoint can redeem it until expiry. Do not publish it,
log it, paste it into tickets, or forward it beyond intended recipients.
The same two-flight catalog and publication-readiness checks apply to
invited sessions. Cancel the allocation to revoke access immediately.
This is not institutional identity or production authorization.
