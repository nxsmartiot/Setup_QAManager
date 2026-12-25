# Nexa Setup & QA Manager
Standalone local factory setup and QA application. Never change the existing Edge Controller or Device Manager repositories without separate authorization.
- Never commit device passwords, VPN tokens, customer data, internal package artifacts, deployment credentials or runtime databases. No default root password in source.
- Treat release files as privileged: pin independent checksums and size, validate metadata, use a narrowly reviewed installer contract, and block unknown applications.
- Require exact SSH key and identity, uncommissioned factory attestation, explicit serial confirmation, explicit physical interface mapping and verified rollback before network changes.
- Keep service network isolated from upstream DHCP-client bridge. Never guess port names, auto-scan or mutate a commissioned device.
- A setup completion is not QA certification. Never mark a test Passed without actual evidence; software fixture results are not physical acceptance.
- Preserve installation/QA journals, audit and history; quarantine uncertain mutations until authenticated reconciliation.
- Run PYTHONPATH=backend python -m unittest discover -s tests -v, then npm ci && npm run build in frontend. Add tests for every safety boundary.
