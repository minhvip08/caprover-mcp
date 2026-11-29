---
name: caprover-rollback
description: Undo a CapRover app config change by restoring one of the backups the caprover MCP takes before every change. Use when the user wants to revert, undo or go back to a previous config, or when an apply reported a failed rollback. Triggers - "rollback config", "khôi phục config", "hoàn tác thay đổi", "quay lại cấu hình cũ", "undo the env change", "restore backup".
---

# Restore a CapRover config backup

The MCP saves the full app definition before each apply (`backup_id` in the apply result). A
restore is itself a planned change, so the same confirm-before-apply rule applies.

## Steps

1. `caprover_list_config_backups` (`app_name`): newest first, each with `id`, `created_at` (UTC)
   and `reason` (`before change plan <id> by <user>`).
2. Pick the backup:
   - "undo the last change" → the newest backup;
   - a specific moment → the newest backup created *before* it;
   - from an apply result → its `backup_id`.
   If it is ambiguous, show the candidates (time in the user's time zone + reason) and ask.
3. `caprover_plan_restore_backup` (`app_name`, `backup_id`) returns the diff between now and the
   backup. Show the `changes` to the user and wait for an explicit yes.
4. `caprover_apply_config_change` with the returned `plan_id`. Report like any apply: applied,
   health, new `backup_id` (the restore can itself be undone), rollback if it happened.

## Notes

- Restoring brings back env vars, instances, ports, HTTP port, HTTPS redirect, websocket and
  exposure settings. It does not change the deployed image: to go back to an older image use the
  dashboard (app → Deployment → version list) or redeploy an older commit from CI.
- "The app config already matches this backup" means nothing to restore.
- Backups are kept per app (default last 50) on the MCP server and contain secrets; never print
  their content.
- If a rollback after a failed apply did not succeed (`rollback.ok: false`), this skill is the fix:
  restore the `backup_id` from that apply result right away, after confirming with the user.
