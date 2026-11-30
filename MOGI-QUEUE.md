# 200 Lounge queue cutover

The V2 mogi queue replaces the gathering, format vote and team draw. The host opens the Switch room and shares its room code in the queue channel. No friend code is required. Reporters still submit results through the existing `/table` flow; queue actions never award MMR, apply penalties, or post results.

## Queue a mogi

1. In your tier's queue channel, use `/start` (or `/mogi start`) to open a queue. Use **Can** to take a spot or **Can Host** to volunteer to host when canning. **Can Host** also marks players who already canned, without moving their spot. The channel shows who canned and the new player count. **Lineup** replies privately and shows current S9 MMR or `Unplaced`. **Drop** is available after a 15-second wait. Players can hold only one active seat. The slash shortcuts `/can` or `/c`, `/canhost` or `/ch`, `/list` or `/l`, and `/drop` or `/d` still work. Use `/da` from any enabled queue channel to drop your seat, including in another tier, after the same wait.
2. The first 12 players start the format vote; up to three later players are listed as standbys in order. Only the 12 starters vote, using the announcement buttons or `/mogi vote`. Use `/votes` to see the open tally or the winning format after it closes. The vote runs for 60 seconds and supports FFA, 2v2, 3v3 and 4v4. In a tie, the opening format wins if it is among the tied formats; otherwise the smallest tied team size wins. The optional `format_size` on `/mogi start` defaults to 2 (2v2), and decides the format when no votes are cast.
3. The bot draws teams once and saves them. Use `/mogi teams` to recover the draw and the Reporter's score template. The host opens the room with the following Lounge settings and posts the room code: 200cc, No Teams, Normal Items, Hard COM, All Vehicles, 12 races.
4. Use `/mogi list` to inspect queues in channels you can view. Staff or a Reporter can use `/mogi remove` to select a member, `/mogi notify` to ping the first 12, and `/mogi end` to close the queue. One of the 12 starters can also close it after it has been full for 40 minutes.

During voting, a departing starter opens a new vote if there is a standby to promote, or reopens the queue to fill the spot. Once teams are drawn, starters should contact staff or a Reporter to be replaced. `/mogi remove` moves the first standby into the same team slot without rerolling. If no standby is waiting, leave the lineup intact until a substitute joins or a queue operator ends it. For a match already in progress, follow Lounge sub rules and report the actual result through `/table` in the configured submission channel.

While a queue is open, the bot warns players after about 25 minutes without a check-in. Use `/mogi touch` to keep your spot. Players get five minutes after the warning is sent; delayed warnings delay removal too. Empty open queues can close after about 30 minutes of inactivity. Full or retained playing rooms close automatically two hours after the room last filled, so an abandoned queue cannot block the tier. Closure does not submit any results.

The roster, votes and saved team draw survive a restart. If a restart interrupts buttons on an old post, use the equivalent slash command. Use `/mogi vote` to vote before the deadline. Reporters still use the existing confirmation flow for `/table`.

## Open the next queue and recruit

After race eight has actually ended, a Reporter or staff member who is not racing in that room can run `/esn race_eight_complete:true` in the tier queue channel. It uses the current room in that channel. The bot does not track race numbers. In the lab, use `/v2mogi esn`.

The next queue opens empty. The previous room keeps its starters, team draw and score template. Its starters cannot join another tier while they are still recorded as playing; its standbys are free to join the new queue and are not entered automatically. Use `/mogi room` to retrieve the old room. When it finishes, a Reporter or staff member should run `/mogi finish` to release its starters. If more than one room matches, a private list shows the format, handoff time and sample player names so you can choose the right room. The two-hour cutoff is a fallback for abandoned rooms, not an indication that a race ended. The Reporter submits actual results through `/table` as usual; those results still have table IDs.

Reporters and staff can use `/p`, `/next`, or `/mogi recruit` to show how many starters are needed and ping the configured recruitment role for that tier. These commands share a five-minute cooldown per tier, even if a queue closes and reopens. Recruitment is only available while a queue is open and still needs starters.

## Enable for a trial

- First deploy the code with `LOUNGE_MOGI_QUEUE_ENABLED` unset. Existing table and moderation commands work independently of the queue feature.
- If the existing tier submission channels are visible and writable for eligible players, reuse them. Otherwise, set `tiers.<tier>.queue_channel_id` in the private runtime JSON to the correct Discord text channel ID for each tier that needs a separate queue channel. Use a separate queue channel from the results channel, with the intended tier role visibility and posting restrictions. Keep existing submission and results IDs unchanged.
- To enable recruitment, set `tiers.<tier>.recruitment_role_id` to the ID of a dedicated role for that tier. Set it independently for each tier that should receive pings. Leaving it unset or null disables recruitment pings for that tier; they never fall back to `@here` or `@everyone`. The role must exist in the server and be mentionable by the bot in that queue channel.
- Check that the bot can view and send messages in every queue channel, eligible players can use slash commands there, and staff/Reporters can use queue moderation. Give the bot Attach Files so it can deliver long score templates. Test with ordinary members as well as staff; Discord administrators do not have the same channel view as an ordinary member.
- In the intended Railway bot service, set `LOUNGE_MOGI_QUEUE_ENABLED=1` and apply the deployment. To test only Tier All, also set `LOUNGE_MOGI_QUEUE_TIERS=tier-all`; if that setting is unset, all configured tiers are enabled. Once startup completes, check that `/mogi` appears and that it is rejected in an unconfigured channel. In the lab, use `/v2mogi` in the debug channel with the flag enabled. Do not open queues in both MogiBot and V2 for the same tier; keep one roster per room.
- In a controlled test, verify join/drop order, a full-run vote and draw, post-vote standby handling, and staff closure. Exercise the `/esn` handoff and check `/mogi room` and `/mogi finish` on the previous room. Verify an unrelated user cannot moderate and a still-playing starter cannot join. Test `/p` and `/next` with a test role; confirm only that role is mentioned and both respect the cooldown. Confirm `/table` still opens the existing review with the queue feature on. Use a lab or an authorized test group for this exercise; do not submit a fabricated rated table in production.

If the queue needs to be taken offline, unset `LOUNGE_MOGI_QUEUE_ENABLED` (or set it to `0`) and redeploy. Tell players which tool to use for new mogis and record any ongoing lineup first; the rollback does not move it to MogiBot. Keep the existing persistent database and do not restore an old backup just to disable queues. `/table` remains available for real matches already played.

## MogiBot feature coverage

Use [255MP’s hosted MogiBot documentation](https://255mp.github.io/) for the original feature inventory and the [200 Lounge joining rules](https://github.com/PuffRepo/200-lounge.com/blob/codex/s9-website-review/public/rules/en.md#iv-joining-an-event) for server policy. The [older MogiBot repository](https://github.com/255MP/mogibot/tree/master) predates some of the hosted features. The hosted documentation’s defaults are not a record of this server’s old settings.

| Hosted feature | Status in this release |
| --- | --- |
| Start/can/drop, 12 starters + 3 standbys, automatic format poll and team draw | Available. Opening posts have Can, Can Host, Drop and Lineup buttons. The full-room post has format buttons. The slash commands also work. |
| Current lineup and MMR | Private replies via `/list`, `/l`, `/s`, `/lineup`, `/lu`, `/mmrlu`, and `/lrlu` label ratings with `MMR` or show `Unplaced` (the Lounge has no separate LR). |
| Active queues and lineups | `/mogilist` or `/ml` summarizes queues; `/mogilistlineup` or `/mllu` shows each full roster. Both replies are private and include only accessible channels. |
| Drop from all queues | `/dropall` or `/da` leaves your seat across enabled tiers. V2 permits one active seat, and neither drop command bypasses the active-room substitute requirement. |
| End, remove, notify starters and view vote tally | Available under `/mogi` and as `/end`, `/remove` or `/r`, `/notify`, and `/votes`. Removal uses a member rather than a mutable lineup number. |
| `/esn`, `/next`, `/p` | Available. A non-racing Reporter or staff member confirms race eight and starts the next queue without losing the previous roster. Recruitment pings use the dedicated tier role and a shared five-minute cooldown. |
| Idle warning, idle removal and full-room auto-end | Warning at about 25 minutes of waiting, five minutes to check in after delivery, and automatic closure of full or retained rooms two hours after filling. |
| Volunteer hosting | Can Host, `/canhost` and `/ch` flag host volunteers. Lineup shows the flag; the players still choose a host, who shares the room code. |
| Bagging (`/canbag`, `/cb`) and friend code storage | Not included. Can Host does not request a friend code. |
| Multiple queue membership, channel-level controls, sticky lists, role overrides and bulk reset | No direct parity. V2 enforces one active lineup per player and uses configured tier channels and existing Lounge roles. |
| 5v5/6v6, separate RandomBot/FriendBot commands, disabled queue move/swap commands | Outside this release. The Lounge’s active S9 result formats are FFA, 2v2, 3v3 and 4v4. |

## Correct two teammate scores after publication

Use `/swapscore player1:<name> player2:<name> mogi_id:<V2 table ID> reason:<reason>` in the table's configured tier submission or results channel. Use the exact names displayed on the recorded table, even if a player has since renamed. The submitting Reporter or staff can review and confirm the swap. Staff can also do it in the configured debug channel. In the lab, use `/v2swapscore`.

A confirmed swap updates both players' individual score statistics and refreshes the original results image. It records the old and new scores and leaves team totals and the MMR ledger unchanged. If the post edit fails, staff can retry it using `/publishretry` with that table ID; do not submit the table again.

For unconfirmed tables, cancel the old preview and submit corrected scores. For players on different teams, disputes, or swaps that would change an original placement MMR, use the existing staff correction workflow.
