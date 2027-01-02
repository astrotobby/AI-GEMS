# YouTube verification log 2027-01-02

A slot is published only after the YouTube Data API reports the ledger video ID as public.
Scheduler recovery success is not publication.

| Slot | Channel | Video ID | Duration (s) | Visibility | State | Shorts |
|---|---|---|---|---|---|---|
| 10:00 | astrotobby | — | — | — | failed | — |
| 12:00 | digital_nomad | — | — | — | failed | — |
| 15:00 | astrotobby | — | — | — | in_progress | — |
| 18:00 | digital_nomad | — | — | — | failed | — |
| 20:00 | astrotobby | — | — | — | missing | — |

Shorts are tracked separately at 2 per channel per Kenya day.
A Short counts as published only when the YouTube Data API reports the ledger video ID as public on the matching channel.

| Channel | Slot | Video ID | Visibility | State |
|---|---|---|---|---|
| astrotobby | first | — | — | in_progress |
| astrotobby | second | — | — | in_progress |
| digital_nomad | first | — | — | missing |
| digital_nomad | second | — | — | missing |
astrotobby: 0/2 published Shorts
digital_nomad: 0/2 published Shorts
