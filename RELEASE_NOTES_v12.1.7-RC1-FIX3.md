# v12.1.7 RC1 FIX3

- Live-tested both English and Turkish FIX3 packages in a Discord environment on 2027-01-01; both worked successfully in the tested setup.
- Fixed nullable Community Updates and Safety Alerts channel reference cleanup for discord.py 2.7.1.
- Kept the fail-safe cleanup guard: if a channel reference cannot be cleared and verified, channel/role deletion does not begin.
- Restored 83/83 channel/category structure, 44/44 ordinary roles, channel order, and 2/2 AutoMod rules in the maintainer's recorded live run.
- Created the local HTML bot installation center and text checklist.
- Discord server feature entitlements and member presence still determine which optional items can be copied.
- No source Python behavior is changed by this licensing/documentation repackaging.
