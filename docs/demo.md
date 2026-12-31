# Five-minute demo

**Before you start.** Deploy with `schedule_minutes = 1` and `fault_injection = true`. Run `uv run python scripts/live_tests.py workflows` about 30 minutes earlier, so that claims, a failure and an alert already exist. Open the Workbook and the alert email.

**0:00 The Workbook.** *Business operations*, last hour.
"Each claim is counted once, in its current state, however often it was retried. One failed, and some were rejected. Rejected means bad input. Failed means our side broke."

**0:45 A slow claim.** Click the slow-agent claim, whose ID is in the test report under `slow agent`. (The very slowest one is the claim that survived a crash. It makes a good second example.)
"This took about 45 seconds longer than the others. The bar shows where: the agent. Not the queue, and not our code. The bars add up to the total, because agent time is taken out of worker time."

**1:45 Follow the ID.** Point at the timeline, then the traces.
"One correlation ID, two traces: the upload, and the work. They are linked, not joined. Merging them would make waiting look like work."

**2:30 The failure.** Switch to *Platform health*. Click the failed job.
"It was tried five times, for the same reason. Then its message went to the dead-letter queue, where nothing is lost and nothing loops."

**3:15 The alert.** Show the email.
"Azure shows that the alert fired. This email shows that a person got it. Those are two different facts, and we check both. It names the runbook."

**3:45 Fix and replay.** Run `uv run python scripts/operate.py replay <job ID>`.
"A new job, linked to the old one. If I run it again, I get the same job, so nobody can process a claim twice by accident."

**4:30 Explain one claim.** Run `uv run python scripts/operate.py job <correlation ID>` for the slow claim.
"Uploaded, waited for the timer, queued, worked on, and most of the time was spent in the agent. The total and the review flag came from code, not from the model. And none of the claim's contents are in these logs."
