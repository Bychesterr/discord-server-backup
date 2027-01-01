# Discord Server Backup & Restore — v12.1.7 RC1 FIX3

**Bilingual source-available project (English / Turkish).** This release provides separate EN and TR distributions. It uses an official Discord bot account and creates ZIP backups of supported server structure for restoration to another server.

> **Licensing:** PolyForm Noncommercial License 1.0.0 for permitted noncommercial use. Commercial use generally requires a separate written commercial license. See [`LICENSE`](LICENSE) and [`COMMERCIAL-LICENSING.md`](COMMERCIAL-LICENSING.md). This is source-available software, not OSI-approved open-source software.

## Choose your language

- `EN/` — English application, instructions, and `translations_en.json`.
- `TR/` — Turkish application and instructions.

The application does not have an in-program language selector in FIX3. Use the matching language folder/package.

## Features

- ZIP backups and clean restore / source-to-target copy.
- Role recreation, permissions and relative hierarchy.
- Category/channel restoration and permission overwrites.
- Supported server identity and images, subject to Discord feature entitlements.
- AutoMod and supported Community/security settings.
- Member-role assignments for members already present in the destination.
- Bot inventory and local HTML OAuth2 installation page.
- Restore diagnostics, role-order report, and rate-limit resume state.

## Safety and limitations

Clean restore deletes manageable target channels/categories and ordinary roles. Existing messages in deleted channels are not backed up and will be lost. The tool creates a best-effort ZIP backup of the target before cleanup. `@everyone`, the bot's own roles, and Discord-/integration-managed roles are preserved. Discord permissions, role hierarchy, server feature entitlements, and API limitations still apply. Never use a user-account token.

Test only on a disposable server first. The maintainer live-tested the English FIX3 copy flow on 2027-01-01. The Turkish package has been checked for source equivalence and static packaging, but has not had a separate live Discord run documented here. This is not a guarantee for every server configuration.

## Install

See `EN/discord_backup_tool/INSTALL.txt` or `TR/discord_backup_tool/KURULUM.txt`. Python 3.10+ is required; install the pinned dependencies from each package's `requirements.txt`. Enable Server Members Intent in the Discord Developer Portal. Use a bot token only.

## Licensing

- Permitted noncommercial use, modification and redistribution are governed by the exact PolyForm Noncommercial License 1.0.0 in `LICENSE`.
- Commercial uses not already permitted by that license require a separate written commercial license before use.
- The intended commercial model is a negotiated revenue-share royalty. **No default percentage has been set.** The percentage, royalty base, reporting, audit, payment, and scope must be written into an agreement signed by both parties.
- PolyForm Noncommercial includes specific permitted-use provisions for certain charitable, educational, public research, public safety/health, environmental-protection, and government institutions. Read the license text itself; this README does not override it.

See `COMMERCIAL-LICENSE-AGREEMENT-DRAFT.md` for a negotiation template only. It is not a signed agreement. Commercial licensing enquiries: **thebychesterr@gmail.com**. For private security reports, use the same address listed in `SECURITY.md`.

## Contributions

Do not submit code contributions for merging until a contributor agreement / CLA has been prepared and accepted. The maintainer intends to offer separately licensed commercial rights; contributors must expressly grant the necessary rights before their code can be included in commercial dual licensing. Issues and bug reports are welcome. Never include tokens, private server IDs, backup ZIPs, or diagnostic logs.

## Third-party packages

See `THIRD-PARTY-NOTICES.md`. Dependencies remain under their own licenses and are not relicensed by this project's license.
