# Security Policy — Xiexie VPN Linux Client

## Supported Versions

Security fixes are actively provided for the latest official release of the Xiexie VPN Linux client:

| Version | Supported |
| ------- | --------- |
| Latest release | Yes |
| Older releases | No — please upgrade to the latest release |

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues, pull requests, or community chat channels.

Instead, report vulnerabilities privately through either of the following official channels:

1. **GitHub Security Advisories (Preferred):**
   Submit a private vulnerability report at:
   https://github.com/xiexievpn/xiexievpn-linux/security/advisories/new
2. **Email:**
   Send details to **support@xiexievpn.com** with `[SECURITY]` in the subject line.

### What to Include

To help us reproduce and remediate the issue quickly, please include:

- Client version and Linux distribution / desktop environment / architecture
- Clear step-by-step reproduction instructions or a minimal proof of concept
- Affected files, scripts, or proxy/tunneling behaviors (e.g., privilege drop handling, DNS/traffic leak, update verification)
- Potential security impact and any suggested remediation

### Response & Disclosure Timeline

- **Initial acknowledgment:** within 48 hours
- **Triage & severity assessment:** within 5 business days
- **Coordinated disclosure:** we will keep you updated on patch progress and coordinate public disclosure after a fix is released

## Micro Bug Bounty Program (Planned)

We value independent security research. A formal **Xiexie VPN Micro Bug Bounty Program** (covering verified client, update-mechanism, and tunnel-leak vulnerabilities with defined severity tiers and rewards) is currently being finalized.

Until reward tiers are published, valid and responsibly disclosed security reports remain eligible for researcher credit (with your consent) and retroactive consideration once the program launches.

## Safe Harbor & Testing Rules

Please only test against your own account and local devices. Do not perform denial-of-service attacks, automated scraping/flooding of production infrastructure, social engineering, or unauthorized access to other users' data.
