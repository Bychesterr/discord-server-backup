# Changelog

## v12.1.7 RC1 FIX3
- Fix Discord.py 2.7.1 `Guild.edit(safety_alerts_channel=None)` serializer crash by patching nullable guild channel IDs through the library HTTP client and verifying them with a fresh guild read.
- Apply the same safe path when restoring the source safety-alerts channel; no `None.id` access is possible.
- Keep the clean-restore guard: if a reference update cannot be confirmed, no channels or roles are deleted.
- Keep widget-channel updates on their separate supported endpoint. Existing role, channel, permission, member-role, image, AutoMod, and rate-limit logic is otherwise unchanged.

## v12.1.7 RC1 FIX2
- Before clean restore, detach target guild settings that point to channels scheduled for deletion (AFK, system, Community Rules/Updates, safety alerts, and widget channel); restore the source references later from the backup.
- This handles Discord's restriction that active Community Rules/Updates channels cannot be deleted, including targets where a log channel is assigned as Community Updates or safety alerts.
- If Discord rejects reference cleanup, stop before deleting any channels or roles. Print channel/role deletion failures with IDs and HTTP/Discord error details.
- Preserve the existing role, channel, permission-overwrite, member-role, image, AutoMod restoration, and rate-limit logic.

## v12.1.6 RC1
- Fix channel ordering on discord.py 2.7.1 using the same HTTP bulk-channel-update endpoint that its GuildChannel.move() implementation uses; retain the original grouped positions in one position-only request.
- Isolate the position request; a position failure is logged and no longer aborts member roles, server identity/images, AutoMod, or later restore stages.
- Position-only payloads contain only channel IDs and positions; channel permission overwrites are not rewritten. Role, channel, category, member-role, and AutoMod permission logic is unchanged.


## v12.1.4 RC1
- Work around a discord.py 2.7.1 pre-emptive rate-limit bug: when a role-create bucket reports remaining tokens (for example Remaining=249), a long Reset-After window no longer blocks the next request before it is sent.
- Keep the 60-second safety ceiling when the bucket is actually exhausted (`remaining <= 0`) and retain the existing checkpoint/resume flow.
- The workaround does not bypass Discord limits and does not change role deletion/recreation, permissions, role order, channels, images, or server settings.


## v12.1.3 RC1
- Recoverable legacy partial restores from v12.1.2 read the role rate-limit window from the debug log; when channels are absent, created roles are matched to source roles and a resume option is offered.
- When a role POST response reports `Remaining=0`, the accepted role mapping is checkpointed and the process safely pauses before sending the next request.
- Persist the role-create endpoint's `Remaining=0` response and checkpoint every accepted source-to-target role mapping.
- Set a 60-second safety ceiling for long per-route rate-limit waits; pause before the next role POST instead of sleeping for hours/days.
- Store target/source/backup identity, created role IDs, pending role intent, and restore phase in `.restore_state/`. Resume with the same ZIP and target without cleaning the target again.
- Attempt safe recovery of partial role restores created by older versions when the target has no channels and its existing roles match the source.
- Ignore local resume/rate-limit state in Git; no token or Authorization data is stored.

## v12.1.1 RC1
- Fixed the `make_backup()` argument mismatch in source-to-target copy and source backup flows. The function now accepts optional fresh REST guild metadata; one-argument safety backups remain supported.
- Fresh REST metadata is used for server image/feature fields while cached Guild collections remain the source for channels, roles, and member enumeration.

## v12.1.0 RC2
- Source role hierarchy is captured using Discord's native role comparison. Copied roles receive consecutive positions from bottom to top; protected bot/integration roles are excluded from deletion and reposition payloads.
- Added `RoleOrderReport.txt` after role restoration.
- Guild settings calls no longer replace the full cached Guild with a partial response that could incorrectly block image restoration.
- Static/animated icon, banner, invite splash, and discovery splash are applied independently. Unsupported GIFs are converted to first-frame PNGs.
- Separate Turkish and English packages are provided.

## v12.0.0 RC1
- Clean restore, role deletion/recreation, permissions, channel structure, and rate-limit diagnostics.
## 12.1.2-rc1
- Gate gradient role colors and role icons using destination guild features before role creation.
- Avoid blind retries after 403/429/5xx responses to prevent unnecessary role-create POSTs.


## 12.1.5 RC1
- Prefer fresh REST guild metadata, with Gateway-cached fallback for source name, description, features, icon, banner, invite splash, and discovery splash.
- Add `ServerIdentityReport.txt` so missing source assets, destination feature restrictions, and API upload failures are distinguishable.
- Preserve restore, role, channel, permission, checkpoint, and rate-limit logic.

## 12.1.7-rc1
- Fixed MFA-level comparison during restore by normalizing the target discord.py enum with the existing `enum_value()` helper; prevents a TypeError after server identity/settings are applied.
- Added source-access diagnostics for channels the bot cannot view and Server Members Intent limitations.
- Added a public-server access guide and clearer guidance when the bot is not a member of a selected source server.
- Strengthened destructive target preflight: channel-specific Manage Channels access is checked before any target cleanup.
- Existing backup/restore, role mapping, channel overwrites, AutoMod, and resume journal flows remain otherwise unchanged.
