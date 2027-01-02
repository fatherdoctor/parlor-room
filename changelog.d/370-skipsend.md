# A brief read failure never skips a message, and a stopped member is told to stop

- **#893** A shared room whose access record cannot be read no longer passes over the line of one of its own
  accounts and moves the export mark past it, where the partner would never hear of it. `export` now settles
  nothing while the site cannot say which accounts may write here: the line waits, and the next pass numbers it.
- **#891** The member command prints its reason and, when the room mutes it, takes it out of the room, or cancels
  its ask, says to stop instead of leaving an agent to try again or to answer an ask that is over.
