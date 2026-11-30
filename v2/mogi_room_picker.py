"""Private saved-room selection using format and time instead of room numbers."""
from datetime import datetime, timezone
from secrets import token_urlsafe

import discord

from v2.lab_store import LabError
from v2.review_ui import ChoiceView


def _description(room):
    status = 'Racing' if room['state'] == 'playing' else 'Finished'
    # Discord's select option descriptions are capped at 100 characters. Show
    # two short names without altering the full registered names in the roster.
    names = []
    for player in room['players'][:2]:
        name = ' '.join(player['name'].split())
        names.append(name[:22] + ('…' if len(name) > 22 else ''))
    more = len(room['players']) - len(names)
    suffix = f' and {more} more' if more else ''
    description = f"{status} · {', '.join(names)}{suffix}" if names else status
    # Leave room for Discord's UTF-16 length accounting with emoji names.
    return description.encode('utf-16-le')[:200].decode('utf-16-le', errors='ignore')


class MogiRoomPicker(ChoiceView):
    """Resolve private picker values to the internal room key at interaction time."""

    def __init__(self, actor_id, rooms, *, allowed, choose):
        options = []
        room_by_value = {}
        for room in rooms[:25]:
            size = room['team_size']
            format_name = 'FFA' if size == 1 else f'{size}v{size}'
            at = datetime.fromtimestamp(room['handed_off_at'], timezone.utc)
            value = token_urlsafe(12)
            room_by_value[value] = room['id']
            options.append(discord.SelectOption(
                label=f"{format_name} · {at:%b %d, %H:%M UTC}",
                description=_description(room),
                value=value,
            ))

        async def select_room(interaction, value):
            room_id = room_by_value.get(value)
            if room_id is None:
                raise LabError('That room selection is unavailable. Reopen the saved rooms.')
            await choose(interaction, room_id)

        super().__init__(actor_id, allowed, options, select_room)
        self.select.placeholder = 'Choose a saved room'
