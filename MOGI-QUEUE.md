# 200 Lounge queue cutover

The V2 mogi queue replaces the gathering, format vote and team draw. The host opens the Switch room and shares its room code in the queue channel. No friend code is required. Reporters still submit results through the existing `/table` flow; queue actions never award MMR, apply penalties, or post results.

## Queue a mogi

- Use `/c` or `/can` in the tier's queue channel to take a spot. If there is no active mogi, this opens the queue and takes the first spot. `/ch` or `/canhost` does the same and marks you as willing to host. If you already have a spot, volunteering does not move you. `/start` still opens an empty queue and accepts an optional fallback format.
- The opening post has **Can**, **Can Host**, **Drop**, and **Lineup** buttons. Successful cans, `/l` or `/list`, and `/teams` post in the channel. The lineup uses an inline code `Mogi List` header and numbered entries with each player's current MMR or **Unplaced**.
- Use `/d` or `/drop` after the 15-second wait to leave and post a drop notice. `/da` or `/dropall` does the same privately from any enabled queue channel. The first 12 spots lock as soon as the format vote opens: those players must ask a Reporter or staff member to arrange a substitute. Standby players can still drop after the normal wait. After a voluntary drop, wait 15 seconds before joining any queue.
- While the queue is filling, each player keeps their spot by posting in that queue channel. After 25 minutes since joining or their last post, the bot tags them to check in. They get five more minutes once Discord accepts the warning, then the bot removes their spot and tags them again. If the warning fails, the bot retries it before starting the five-minute countdown. A message by someone else or in another channel doesn't extend the timer. The bot uses the message timestamp and sender/channel IDs without reading or storing the text. The timer stops once the room fills. Players with Restricted chat can use the commands below to check in.
- At six and eleven players, the bot posts `@here +6` and `@here +1` respectively, once per milestone per queue. It skips counts that are no longer current. If Discord doesn't allow it to ping `@here` in that channel, the remaining spots are posted without a ping.
- The first 12 players vote on FFA, 2v2, 3v3 or 4v4. If a format button shows “This interaction failed,” use `/vote` while voting is still open. Your latest choice takes precedence. The vote runs for 60 seconds; `/votes` shows the tally. The opening format wins ties it is part of, otherwise the smallest tied team size wins. The default is 2v2, which also wins if no votes are cast. Up to three additional players can wait on standby once the room fills.
- A completed vote saves a team draw and posts it under `Mogi Teams`, using the same inline code heading and number style as `Mogi List`. Use `/teams` to repost it and the Reporter's score template. The host posts the room code and opens the room with the Lounge settings: 200cc, No Teams, Normal Items, Hard COM, All Vehicles, 12 races.
- FFA lists players from highest to lowest MMR at the time of the draw, with **Unplaced** players last. Both team draw modes display teams from highest to lowest average MMR, so Team 1 is the top seed. The score template keeps the draw order; enter each score next to the matching name. The default balanced draw minimizes the gap between the highest and lowest team averages and favors more even totals across all teams when tied. Random mode groups players without balancing by MMR. Team averages use the configured S9 placement estimate of 3,750 for unplaced players and are marked as estimated when applicable. This does not change anyone's rating.

Use `/queues` or `/ml` for a private summary and `/lineups` or `/mllu` for private rosters across the tiers you can see. In production, queue commands are top-level commands; there is no `/mogi` prefix. For isolated lab testing, use the corresponding subcommands under `/v2mogi`.

Reporters and staff can use `/remove` or `/r` to remove a member, `/notify` to ping the first 12, and `/end` to close the queue. One of the first 12 players can also close it after it has been full for 40 minutes.

During voting, if a Reporter or staff member removes one of the first 12 players, the bot opens a new vote if a standby can move up, or reopens the queue if none is available. Once teams are saved, use `/remove` to move the first standby into the same team slot. The incoming player's rating can change the team's displayed seed without changing their teammates. For a match in progress, follow the Lounge substitution rules and use `/table` to report its real result.

If the bot restarts, rosters and votes are saved; use slash commands if buttons on an old message stop working. A full or retained playing room closes automatically after two hours as a fallback. Table reporting is separate.

## Play with Restricted chat

**Restricted** mutes regular chat. Players with that role can still use **Can** or `/can`, play and vote. Ask another player to host and share the room code. **Loungeless** still blocks Lounge play.

- While waiting in the queue, use `/checkin` in that channel to renew your spot privately, without posting a chat message.
- Anyone queued or racing can use `/s phrase:nice` or `/s phrase:MKS` in their enabled queue channel, including players with Restricted chat. `/s` is short for `/say`. Start typing a track's name or code to see choices such as `MKS — Mario Kart Stadium`. Choosing a track posts its code and a card with the full name and Nintendo's course image. Both aliases share a ten-second cooldown per player, and a successful post keeps your spot while waiting. `/checkin` is still for players with Restricted chat. In the lab, use `/v2say` and `/v2mogi checkin`.

## Open the next queue and recruit

After race eight, a Reporter or staff member who is not racing in the room can run `/esn race_eight_complete:true` (or `/nextqueue`). The previous room keeps its 12 players, team draw and score template. Those players cannot queue again until staff or a Reporter runs `/finish`. Standbys are free to can for the new queue. Use `/room` to retrieve an older roster. If more than one room matches, these commands offer a private picker showing the format and handoff time. No mogi number is needed; published results still have table IDs.

Reporters and staff can also run `/recruit` or `/p` to ping the configured **tier role** while there are open seats. These aliases share a five-minute tier cooldown. The manual recruitment command is independent of the automatic `@here` milestones.

Use `/notifyme` in a queue channel to get one private DM when that tier reaches 10 players. To pick another count, use `/notifyme players:6` (1–12). The alert can wait for the next queue and expires after 24 hours. You only get the DM if you aren't already queued or racing. Use `/unnotifyme` in the same channel to cancel. The bot won't ping the channel if your DMs are closed. In the lab, use `/v2notifyme` and `/v2unnotifyme`.

## Railway rollout

- Deploy the code with the existing variables and persistent database. Enable queues with `LOUNGE_MOGI_QUEUE_ENABLED=1` and choose tiers with `LOUNGE_MOGI_QUEUE_TIERS` (for example `tier-all,tier-a,tier-b,tier-c`; unset means all configured tiers). Use the existing tier submission channels if eligible players can read and send messages there. Otherwise configure `tiers.<tier>.queue_channel_id` in the private runtime JSON. Keep submission and results IDs unchanged.
- In the Railway bot service's **Variables**, set `LOUNGE_MOGI_TEAM_DRAW=balanced` (the default when unset) or `LOUNGE_MOGI_TEAM_DRAW=random`, then deploy the change. The startup log shows which mode is active. The setting applies to future draws; finalized rooms keep their teams. Both modes still display teams and FFA players in MMR order and preserve draw order in the Reporter's score template.
- In each queue channel the bot needs **View Channel**, **Send Messages** and **Attach Files** for long score templates. For actual automatic `@here` pings, allow **Mention @everyone, @here, and All Roles** on the bot in the queue channels where pings are wanted. Give eligible players **Use Application Commands** for slash commands and regular players **Send Messages** to check in by chatting. No Message Content intent is needed.
- In each enabled queue channel, keep **View Channel** and **Use Application Commands** available to players with **Restricted**, and deny **Send Messages** and **Send Messages in Threads**. Test the effective permissions on a Restricted member with their normal tier roles; other role or member overwrites can change the result. Use the role's channel permissions, not Discord Timeout, to keep app commands available.
- The `/s` and `/say` allowlist defaults to `nice` and all 96 [Players' Page track codes](https://mariokartplayers.com/mk8dx/courselist.php?system=Switch-150cc). These are community abbreviations. `bRR` also selects `bRR7` (3DS Rainbow Road); `bRRw` is Wii Rainbow Road. The cards use the [in-game course icons](https://www.mariowiki.com/Gallery:Mario_Kart_8_Deluxe#Course_icons_2) from Nintendo's game, hosted by Super Mario Wiki. Give the bot **Embed Links** in queue channels for cards; otherwise it can post the full name as text.
- To replace the whole phrase list, set the optional Railway bot-service variable `LOUNGE_RESTRICTED_CHAT_PHRASES` to a comma-separated list, such as `nice,MKS,bAtD`, and deploy. Unset it to restore the default. Codes and phrases are matched without regard to case. If the value is invalid, both phrase commands are disabled and the rest of the bot keeps running.
- Set `tiers.<tier>.recruitment_role_id` only if that tier should use the manual `/p` or `/recruit` ping. The role must exist and be mentionable by the bot; those commands have no broad-ping fallback.
- The 25-minute reminder and five-minute response window replace the earlier shorter timer. Full rooms retain their roster and votes. For the live check, use a non-staff account to can with no queue open, post chat to renew its spot, and try the vote buttons and public list/teams. Test actual pings in the intended channels with staff first. Never submit a fabricated rated table in production.
- Keep one queue bot per tier. To turn V2 queues off, unset `LOUNGE_MOGI_QUEUE_ENABLED` or set it to `0` and redeploy. Keep the existing database so the saved results are available.

The [hosted MogiBot documentation](https://255mp.github.io/) describes the original feature set. The [200 Lounge rules](https://github.com/PuffRepo/200-lounge.com/blob/codex/s9-website-review/public/rules/en.md#iv-joining-an-event) govern play. V2 uses room codes; no friend code is required.

## Correct two teammate scores after publication

Use `/swapscore player1:<name> player2:<name> mogi_id:<V2 table ID> reason:<reason>` in the table's configured tier submission or results channel. Use the exact names displayed on the recorded table, even if a player has since renamed. The submitting Reporter or staff can review and confirm the swap. Staff can also do it in the configured debug channel. In the lab, use `/v2swapscore`.

A confirmed swap updates both players' individual score statistics and refreshes the original results image. It records the old and new scores and leaves team totals and the MMR ledger unchanged. If the post edit fails, staff can retry it using `/publishretry` with that table ID; do not submit the table again.

For unconfirmed tables, cancel the old preview and submit corrected scores. For players on different teams, disputes, or swaps that would change an original placement MMR, use the existing staff correction workflow.
