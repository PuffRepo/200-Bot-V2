# 200 Lounge queue cutover

The V2 mogi queue replaces the gathering, format vote and team draw. The host still opens the Switch Friend Room and shares their Friend Code. Reporters still submit results through the existing `/table` flow; queue actions never award MMR, apply penalties, or post results.

## Queue a mogi

1. In your tier's queue channel, run `/mogi start` to open an empty queue. Use `/mogi join` to take a spot, `/mogi lineup` to check the roster and current S9 MMR, and `/mogi drop` to leave. Players can join only one active queue or lineup at a time. The production shortcuts `/start`, `/can` or `/c`, `/list` or `/l`, and `/drop` or `/d` work in the same channels. Use `/da` from any enabled queue channel to leave your own active slot, including in another tier.
2. The first 12 players start the format vote; up to three later players are listed as standbys in order. Only the 12 starters vote, using the announcement buttons or `/mogi vote`. Use `/votes` to see the open tally or the winning format after it closes. The vote runs for 60 seconds and supports FFA, 2v2, 3v3 and 4v4. In a tie, the opening format wins if it is among the tied formats; otherwise the smallest tied team size wins. The optional `format_size` on `/mogi start` defaults to 2 (2v2), and decides the format when no votes are cast.
3. The bot draws teams once and saves them. Use `/mogi teams` to recover the draw and the Reporter's score template. The host shares their Friend Code and opens the room with the Lounge settings: 200cc, No Teams, Normal Items, Hard COM, All Vehicles, 12 races.
4. Use `/mogi list` to inspect queues in channels you can view. Staff or a Reporter can use `/mogi remove` to select a member, `/mogi notify` to ping the first 12, and `/mogi end` to close the queue. One of the 12 starters can also close it after it has been full for 40 minutes.

During voting, a departing starter opens a new vote if there is a standby to promote, or reopens the queue to fill the spot. Once teams are drawn, starters should contact staff or a Reporter to be replaced. `/mogi remove` moves the first standby into the same team slot without rerolling. If no standby is waiting, leave the lineup intact until a substitute joins or a queue operator ends it. For a match already in progress, follow Lounge sub rules and report the actual result through `/table` in the configured submission channel.

Waiting spots expire after about 30 minutes; use `/mogi touch` to renew while waiting. The roster, votes and saved team draw survive a restart. If buttons on an older vote stop responding, use `/mogi vote` before the deadline. A queue or vote only organizes the roster; Reporters still use the existing confirmation flow for `/table`.

The existing Lounge rules allow nonparticipants to run `/esn` manually after race 8 to start the next queue. This release does not implement `/esn`. Ask a queue operator to coordinate the handoff without losing the current room’s roster. The bot does not track the race number.

## Enable for a trial

- First deploy the code with `LOUNGE_MOGI_QUEUE_ENABLED` unset. Existing table and moderation commands work independently of the queue feature.
- If the existing tier submission channels are visible and writable for eligible players, reuse them. Otherwise, set `tiers.<tier>.queue_channel_id` in the private runtime JSON to the correct Discord text channel ID for each tier that needs a separate queue channel. Use a separate queue channel from the results channel, with the intended tier role visibility and posting restrictions. Keep existing submission and results IDs unchanged.
- Check that the bot can view and send messages in every queue channel, eligible players can use slash commands there, and staff/Reporters can use queue moderation. Give the bot Attach Files so it can deliver long score templates. Test with ordinary members as well as staff; Discord administrators do not have the same channel view as an ordinary member.
- In the intended Railway bot service, set `LOUNGE_MOGI_QUEUE_ENABLED=1` and apply the deployment. To test only Tier All, also set `LOUNGE_MOGI_QUEUE_TIERS=tier-all`; if that setting is unset, all configured tiers are enabled. Once startup completes, check that `/mogi` appears and that it is rejected in an unconfigured channel. In the lab, use `/v2mogi` in the debug channel with the flag enabled. Do not open queues in both MogiBot and V2 for the same tier; keep one roster per room.
- In a controlled test, verify join/drop order, a full-run vote and draw, post-vote lineup and standby handling, and staff closure. Verify an unrelated user cannot moderate and an ineligible user cannot join. Confirm `/table` still opens the existing review with the queue feature on. Use a lab or an authorized test group for this exercise; do not submit a fabricated rated table in production.

If the queue needs to be taken offline, unset `LOUNGE_MOGI_QUEUE_ENABLED` (or set it to `0`) and redeploy. Tell players which tool to use for new mogis and record any ongoing lineup first; the rollback does not move it to MogiBot. Keep the existing persistent database and do not restore an old backup just to disable queues. `/table` remains available for real matches already played.

## MogiBot feature coverage

Use [255MP’s hosted MogiBot documentation](https://255mp.github.io/) for the original feature inventory and the [200 Lounge joining rules](https://github.com/PuffRepo/200-lounge.com/blob/codex/s9-website-review/public/rules/en.md#iv-joining-an-event) for server policy. The [older MogiBot repository](https://github.com/255MP/mogibot/tree/master) predates some of the hosted features. The hosted documentation’s defaults are not a record of this server’s old settings.

| Hosted feature | Status in this release |
| --- | --- |
| Open/join/drop, 12 starters + 3 standbys, automatic format poll and team draw | Available. Use `/start`, `/can` or `/c`, `/drop` or `/d`, and `/teams`. |
| Current lineup and MMR | Available via `/list`, `/l`, `/s`, `/lineup`, `/lu`, `/mmrlu`, and `/lrlu` (MMR fallback; the Lounge has no separate LR). |
| Active queues and lineups | `/mogilist` or `/ml` summarizes queues; `/mogilistlineup` or `/mllu` shows each full roster. Both replies are private and include only accessible channels. |
| Drop from all queues | `/dropall` or `/da` leaves your seat across enabled tiers. V2 permits one active seat, and neither drop command bypasses the active-room substitute requirement. |
| End, remove, notify starters and view vote tally | Available under `/mogi` and as `/end`, `/remove` or `/r`, `/notify`, and `/votes`. Removal uses a member rather than a mutable lineup number. |
| `/esn`, `/next`, `/p` | Missing. First implement next-queue handoff while the current room is still playing. Then add recruitment pings using the designated tier role and a cooldown. |
| Idle warning, idle removal and full-room auto-end | Waiting seats expire after ~30 minutes; there is a manual check-in. The hosted default warned at 25 minutes, removed 5 minutes later, and auto-ended a full mogi after 120 minutes. The warning and full-room auto-end are missing. |
| Volunteer hosting (`/canhost`, `/ch`, `/host`), bagging (`/canbag`, `/cb`), and friend code storage | Missing; hosting and friend code sharing remain manual. These were optional settings on hosted MogiBot. |
| Multiple queue membership, channel-level controls, sticky lists, role overrides and bulk reset | No direct parity. V2 enforces one active lineup per player and uses configured tier channels and existing Lounge roles. |
| 5v5/6v6, separate RandomBot/FriendBot commands, disabled queue move/swap commands | Outside this release. The Lounge’s active S9 result formats are FFA, 2v2, 3v3 and 4v4. |

For the `/esn` follow-up, retain the old roster and team draw for the Reporter, keep its starters out of the new queue while they are playing, and give a human a way to confirm race-eight eligibility. An end/start shortcut alone would lose the active-room protection.

## Correct two teammate scores after publication

Use `/swapscore player1:<name> player2:<name> mogi_id:<V2 table ID> reason:<reason>` in the table's configured tier submission or results channel. Use the exact names displayed on the recorded table, even if a player has since renamed. The submitting Reporter or staff can review and confirm the swap. Staff can also do it in the configured debug channel. In the lab, use `/v2swapscore`.

A confirmed swap updates both players' individual score statistics and refreshes the original results image. It records the old and new scores and leaves team totals and the MMR ledger unchanged. If the post edit fails, staff can retry it using `/publishretry` with that table ID; do not submit the table again.

For unconfirmed tables, cancel the old preview and submit corrected scores. For players on different teams, disputes, or swaps that would change an original placement MMR, use the existing staff correction workflow.
