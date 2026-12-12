# Move a Lounge profile to another Discord account

1. Privately verify that both accounts belong to the same player and that they control the new account. The old account may have left the server. Have the new account join first; it must be an unregistered human member. Do not run `/verify` on it. This command cannot merge profiles.
2. Wait for any active mogi or pending table for either account to finish, and resolve pending verification, name, or flag requests and blocking results disputes or corrections. Before transferring, make sure any existing **Loungeless** or **Chat Restricted** roles that apply to the player are in place on the new account. If the old account has already left, check staff records for restrictions assigned manually in Discord.
3. In the configured debug channel, a staff member with a configured staff role or **Manage Server** runs:

   ```text
   /change_discord_account old_discord_id:<old numeric ID> new_account:@NewAccount reason:<why>
   ```

   Opening the private preview makes no changes. Check both IDs, then click **Confirm same player**. Only the staff member who opened the preview can confirm.

The transfer keeps the player's verification, match history, MMR, flag, strikes, and saved Lounge restrictions together. The website picks up the change on its next refresh. The bot removes its managed Lounge rank and verification roles from the old account and syncs the new account's managed roles and nickname. Staff, Reporter, and other Discord permissions are not copied.

If the bot says Discord cleanup or synchronization is pending, the transfer is already saved. Staff can retry with `/fix_roles member:@NewAccount` after addressing any Discord permissions or role hierarchy issue. Do not run the transfer again.
