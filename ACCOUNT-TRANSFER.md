# Move a Lounge profile to another Discord account

1. Privately verify that both accounts belong to the same player and that they control the new account. The old account may have left the server. Have the new account join first. If it hasn't registered yet, have the player wait for the transfer before running `/verify`.
2. Wait for any active mogi or pending table for either account to finish, and resolve pending verification, name, or flag requests and blocking results disputes or corrections. Before transferring, make sure any existing **Loungeless** or **Chat Restricted** roles that apply to the player are in place on the new account. If the old account has already left, check staff records for restrictions assigned manually in Discord.
3. In the configured debug channel, a staff member with a configured staff role or **Manage Server** runs:

   ```text
   /change_discord_account old_discord_id:<old numeric ID> new_account:@NewAccount reason:<why>
   ```

   If the new account already verified, add `replace_unused_profile:True`. The bot can replace an unused registration, or one whose only results were reversed through completed corrections and no longer count toward its MMR. For that second case, its Mogi rooms must be closed and finished. Applied results, remaining ratings, active queues, overlapping rosters, restrictions, and a conflicting MKCentral link can still block the transfer. If the bot refuses, leave both accounts in place and review the reason with staff.

   If saved flag changes are the only blocker, check the replacement account’s flag history in staff records. Then use `review_flag_history:True` together with `replace_unused_profile:True`. This option applies to saved flag changes only; the checks for flag requests still apply. Check the final flag in the preview. The original profile’s saved flag choice, including a deliberate clear, takes priority. Otherwise, the replacement account’s valid saved choice can carry over. The flag history stays in the private transfer audit.

   Opening the private preview makes no changes. Check the Discord IDs, the name that will stay, and the MKCentral link. If applicable, check the reversed and cancelled table IDs and the number of closed mogis against staff records. Then click **Confirm same player**. Only the staff member who opened the preview can confirm.

The transfer keeps the player's verification, match history, MMR, flag, strikes, and saved Lounge restrictions together. The website picks up the change on its next refresh. The bot removes its managed Lounge rank and verification roles from the old account and syncs the new account's managed roles and nickname. Staff, Reporter, and other Discord permissions are not copied.

When replacing an eligible registration, the original Lounge name, statistics, and MMR stay. Reversed tables and closed Mogi records remain available for audit. A routine table that was cancelled before it affected ratings can also stay as a record; pending submissions still block the transfer. Past inactivity notices for the new account keep their original recipient and delivery status. A current Mogi seat or unfinished room still blocks the transfer, and a rejoin cooldown must expire before staff can confirm. If the original profile has no MKCentral link, the transfer can keep the link verified on the new account, along with its automatic MKCentral flag if the original profile has no saved flag preference. The bot keeps an audit record of the replaced registration.

If the bot says Discord cleanup or synchronization is pending, the transfer is already saved. Staff can retry with `/fix_roles member:@NewAccount` after addressing any Discord permissions or role hierarchy issue. Do not run the transfer again.
