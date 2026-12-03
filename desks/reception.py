from floor.door_view import read_door_snapshot
from operations.confirmation import current_open_doors
from visits.issue import issue_card
from visits.relay import validate_stamp_halls

# Sentinel distinguishing an omitted ``stamp_halls`` field from an explicit
# JSON null / wrong-typed value, which must be a 400 field error.
_STAMP_HALLS_UNSET = object()


class ReceptionDesk:
    def __init__(self, revisions, routes, cards, directory, relay=None):
        self.revisions = revisions
        self.routes = routes
        self.cards = cards
        self.directory = directory
        self.relay = relay

    def publish_revision(self, revision_id, definition):
        known_doors = read_door_snapshot(self.directory).registered
        revision = self.revisions.publish(revision_id, definition, known_doors)
        return {'revision': revision.id}

    def preview_route(self, revision_id, start, end):
        path = self.routes.preview(revision_id, start, end, current_open_doors(self.directory))
        return {'edges': list(path.edges), 'metres': path.metres}

    def issue_card(self, revision_id, checkpoints, stamp_halls=_STAMP_HALLS_UNSET):
        halls = None
        if stamp_halls is not _STAMP_HALLS_UNSET:
            # The field was supplied: relay cards carry exactly three stops
            # and two ordered, distinct configured hall names.  A null or
            # malformed value is a request field error, not the plain flow.
            if not isinstance(checkpoints, list) or len(checkpoints) != 3:
                raise ValueError('invalid_checkpoints')
            halls = validate_stamp_halls(stamp_halls, self.directory.halls.keys())
        card = issue_card(self.cards, self.routes, revision_id, checkpoints,
                          current_open_doors(self.directory))
        if halls is not None:
            if self.relay is None:
                raise ValueError('internal_error')
            self.relay.configure(card, halls)
        return {'id': card.id, 'revision': card.revision,
                'checkpoints': list(card.checkpoints)}
