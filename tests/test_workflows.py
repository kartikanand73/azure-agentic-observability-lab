"""Business behavior and failure behavior, in both workflow modes where both apply."""

import json

import pytest

from claimslab import faults
from claimslab.agent_client import StubAgent
from claimslab.identity import replay_id_for
from claimslab.lifecycle import STAGES, IllegalTransition, Status
from claimslab.operations import NotReplayable, replay
from tests.fakes import CLAIMS

VALID = "01-professional-office-visit.json"
AT_LIMIT = "11-professional-at-threshold.json"
ABOVE = "12-professional-above-threshold.json"
INVALID = "08-invalid-missing-claim-id.json"


def path(job):
    return [step["to"] for step in job["history"]]


# --- business results ---


@pytest.mark.parametrize(
    ("file", "review", "failed_rules"),
    [
        (VALID, False, []),
        # AWS semantics: exactly at the limit is within it, but close enough for a second look.
        (AT_LIMIT, True, ["amount_not_close_to_limit"]),
        (ABOVE, True, ["amount_within_review_limit"]),
    ],
)
def test_threshold_decisions(either, file, review, failed_rules):
    job_id = either.upload(file)
    either.run()
    job = either.job(job_id)
    result = job["result"]
    assert job["status"] == "COMPLETED"
    assert result["needs_review"] is review
    assert [r["rule"] for r in result["policy_rules"] if not r["passed"]] == failed_rules
    assert (
        result["total_charge_amount"]
        == json.loads((CLAIMS / file).read_bytes())["total_charge_amount"]
    )
    assert job["correlation_id"] == job["job_id"] == job_id


@pytest.mark.parametrize("path_", sorted(CLAIMS.glob("*.json")), ids=lambda p: p.stem)
def test_every_sample_ends_where_it_should(either, path_):
    job_id = either.upload(path_.name)
    either.run()
    expected = "REJECTED" if "invalid" in path_.stem else "COMPLETED"
    assert either.job(job_id)["status"] == expected


def test_rejection_has_a_safe_reason_and_never_reaches_the_agent(either):
    job_id = either.upload(INVALID)
    either.run()
    job = either.job(job_id)
    assert (job["status"], job["history"][0]["reason"]) == ("REJECTED", "missing")
    assert job["reasons"] == [{"field": "claim_id", "code": "missing"}]
    assert either.agent.calls == []


def test_the_two_modes_agree(lab, durable_lab):
    results = []
    for one in (lab, durable_lab):
        job_id = one.upload(ABOVE)
        one.run()
        results.append(one.job(job_id)["result"])
    assert results[0] == results[1]


# --- duplicates and versions ---


def test_same_event_twice_gives_one_job(either, events):
    either.upload(VALID)
    either.uploads.send(either.last_event)
    either.run()
    assert len(either.jobs()) == 1
    assert len(either.agent.calls) == 1
    assert len(events("duplicate_event_ignored")) == 1


def test_new_version_of_a_file_is_a_new_job(either):
    first = either.upload(VALID)
    second = either.upload(VALID)
    either.run()
    assert first != second
    assert {j["status"] for j in either.jobs()} == {"COMPLETED"}


def test_overwritten_file_still_processes_the_original(either):
    first = either.upload(VALID, name="incoming/same.json")
    either.ingest()
    either.upload(ABOVE, name="incoming/same.json")
    either.uploads.waiting.clear()
    either.run()
    assert either.job(first)["result"]["total_charge_amount"] == "145.00"


def test_the_right_one_of_several_versions_is_read(lab):
    jobs = [lab.upload(f, name="incoming/same.json") for f in (AT_LIMIT, VALID, ABOVE)]
    lab.run()
    totals = [lab.job(j)["result"]["total_charge_amount"] for j in jobs]
    assert totals == ["5000.00", "145.00", "5000.01"]


def test_deleted_version_is_rejected(lab):
    job_id = lab.upload(VALID)
    lab.blob_store.versions.clear()
    lab.ingest()
    assert lab.job(job_id)["history"][0]["reason"] == "source_version_gone"


def test_repeated_message_after_the_result_changes_nothing(lab, events):
    job_id = lab.upload(VALID)
    lab.ingest()
    lab.dispatch()
    body = lab.work_queue.waiting[0][2]["body"]
    lab.work()
    before = lab.job(job_id)
    lab.work_queue.send(body)
    assert lab.work() == ["duplicate"]
    assert lab.job(job_id) == before


def test_second_worker_leaves_a_running_job_alone(lab):
    job_id = lab.upload(VALID)
    lab.ingest()
    lab.dispatch()
    store = lab.store("other")
    store.move(store.get(job_id), Status.PROCESSING, lease_seconds=300)
    assert lab.work() == ["duplicate"]
    assert lab.agent.calls == []


def test_only_one_result_can_be_saved(lab):
    job_id = lab.upload(VALID)
    lab.run()
    store = lab.store("late")
    with pytest.raises(IllegalTransition):
        store.move(store.get(job_id), Status.COMPLETED, result={"wrong": True})


# --- lost handoffs ---


def test_crash_between_send_and_save(lab):
    job_id = lab.upload(VALID, fault=faults.DISPATCH_CRASH)
    lab.ingest()
    with pytest.raises(faults.InjectedCrash):
        lab.dispatch()
    assert lab.job(job_id)["status"] == "DISPATCHING"
    assert lab.work() == ["completed"]  # the message did go out
    assert path(lab.job(job_id)) == ["INGESTED", "DISPATCHING", "PROCESSING", "COMPLETED"]


def test_lost_message_is_sent_again(lab, events):
    job_id = lab.upload(VALID, fault=faults.DISPATCH_CRASH)
    lab.ingest()
    with pytest.raises(faults.InjectedCrash):
        lab.dispatch()
    lab.work_queue.waiting.clear()
    assert lab.dispatch() == {}  # the lease still protects it
    lab.clock.advance(121)
    assert lab.dispatch() == {"recovered": 1}
    lab.work()
    assert lab.job(job_id)["status"] == "COMPLETED"
    assert len(events("job_recovered")) == 1
    assert len(lab.agent.calls) == 1


def test_both_messages_arrive_after_a_recovery(lab):
    job_id = lab.upload(VALID, fault=faults.DISPATCH_CRASH)
    lab.ingest()
    with pytest.raises(faults.InjectedCrash):
        lab.dispatch()
    lab.clock.advance(121)
    lab.dispatch()
    assert sorted(lab.work()) == ["completed", "duplicate"]
    assert path(lab.job(job_id)).count("COMPLETED") == 1


def test_worker_dies_after_the_agent_answered(lab):
    """The known window: the model may run twice, but only one result is saved."""
    job_id = lab.upload(VALID, fault=faults.RESULT_CRASH)
    lab.ingest()
    lab.dispatch()
    assert lab.work() == ["crashed"]
    assert lab.job(job_id)["status"] == "PROCESSING"
    lab.clock.advance(301)
    assert lab.work() == ["completed"]
    assert len(lab.agent.calls) == 2
    assert path(lab.job(job_id)).count("COMPLETED") == 1


def test_jobs_are_not_recovered_forever(lab):
    job_id = lab.upload(VALID)
    lab.ingest()
    for _ in range(9):
        lab.dispatch()
        lab.work_queue.waiting.clear()
        lab.clock.advance(901)
    job = lab.job(job_id)
    assert (job["status"], job["history"][-1]["reason"]) == (
        "FAILED",
        "dispatch_attempts_exhausted",
    )


def test_crash_before_the_orchestration_starts(durable_lab):
    job_id = durable_lab.upload(VALID, fault=faults.START_CRASH)
    assert durable_lab.ingest() == ["crashed"]
    assert durable_lab.instances == {}
    durable_lab.ingest()  # Service Bus delivers the event again
    durable_lab.run_workflows()
    assert durable_lab.job(job_id)["status"] == "COMPLETED"


def test_reconciler_starts_what_nobody_started(durable_lab, events):
    job_id = durable_lab.upload(VALID, fault=faults.START_CRASH)
    durable_lab.ingest()
    durable_lab.uploads.waiting.clear()  # the event is lost as well
    assert durable_lab.starter.reconcile() == {"started": 0, "closed": 0}
    durable_lab.clock.advance(61)
    assert durable_lab.starter.reconcile() == {"started": 1, "closed": 0}
    assert durable_lab.starter.reconcile() == {"started": 0, "closed": 0}
    durable_lab.run_workflows()
    assert durable_lab.job(job_id)["status"] == "COMPLETED"
    assert events("job_recovered")[0]["recovery"] == "start_missing"


@pytest.mark.parametrize(
    "activity", ["prepare_claim", "apply_rules", "invoke_agent", "save_result"]
)
def test_every_activity_can_run_twice(durable_lab, activity):
    job_id = durable_lab.upload(VALID)
    durable_lab.ingest()
    durable_lab.run_workflows(crash_after=activity)
    durable_lab.run_workflows()
    job = durable_lab.job(job_id)
    assert path(job) == ["INGESTED", "PROCESSING", "COMPLETED"]
    assert len(durable_lab.agent.calls) == (2 if activity == "invoke_agent" else 1)


def test_dead_orchestration_closes_its_job(durable_lab):
    durable_lab.version = "9.9"  # this deployment has no such workflow
    job_id = durable_lab.upload(VALID)
    durable_lab.run()
    assert durable_lab.starter.reconcile()["closed"] == 1
    assert durable_lab.job(job_id)["history"][-1]["reason"] == "orchestration_failed"


def test_running_instances_keep_their_version(durable_lab, monkeypatch):
    """A breaking change adds a version. Work already under way finishes on the old one."""
    from claimslab import durable

    old = durable_lab.upload(VALID)
    durable_lab.ingest()
    durable_lab.run_workflows(crash_after="invoke_agent")

    def changed(context, job):
        yield context.call_activity("apply_rules", job)  # a different first step
        return (yield from durable._claim_v1(context, job))

    monkeypatch.setitem(durable.WORKFLOWS, "2.0", changed)
    durable_lab.version = "2.0"
    new = durable_lab.upload(VALID)
    durable_lab.run()
    assert durable_lab.job(old)["status"] == durable_lab.job(new)["status"] == "COMPLETED"
    steps = {i: [h[1] for h in durable_lab.instances[i]["history"]][0] for i in (old, new)}
    assert steps == {old: "prepare_claim", new: "apply_rules"}


# --- technical failure, dead letters, replay ---


def test_one_failure_is_retried(either, events):
    job_id = either.upload(VALID, fault=faults.AGENT_FAILURE)
    either.run()
    job = either.job(job_id)
    assert (job["status"], job["worker_attempts"]) == ("COMPLETED", 2)
    assert len(events("retry_scheduled")) == 1


def test_outage_ends_in_failed_and_the_dead_letter_queue(lab, events):
    job_id = lab.upload(VALID, fault=faults.AGENT_OUTAGE)
    lab.run()
    job = lab.job(job_id)
    assert (job["status"], job["worker_attempts"]) == ("FAILED", 5)
    assert job["history"][-1]["reason"] == "injected_failure"
    assert len(lab.work_queue.dead) == 1
    assert len(events("retry_scheduled")) == 4 and len(events("job_failed")) == 1


def test_failed_job_reaches_the_dead_letter_queue_after_a_recovery(lab):
    """Found live: after a crash the job has a new message, with fewer deliveries than attempts."""
    job_id = lab.upload(VALID, fault=faults.AGENT_OUTAGE)
    lab.ingest()
    lab.dispatch()
    store = lab.store("crashed-worker")
    store.move(store.get(job_id), Status.PROCESSING, lease_seconds=300, worker_attempts=3)
    lab.work_queue.waiting.clear()
    lab.clock.advance(301)
    lab.dispatch()
    lab.work()
    assert lab.job(job_id)["status"] == "FAILED"
    assert len(lab.work_queue.dead) == 1


def test_outage_in_durable_mode(durable_lab):
    job_id = durable_lab.upload(VALID, fault=faults.AGENT_OUTAGE)
    before = durable_lab.clock()
    durable_lab.run()
    job = durable_lab.job(job_id)
    assert (job["status"], job["worker_attempts"]) == ("FAILED", 3)
    assert (durable_lab.clock() - before).total_seconds() >= 30  # waited 10, then 20 seconds


def test_malformed_event_is_dead_lettered(lab):
    lab.uploads.send("not an event")
    assert lab.ingest() == ["dead"]
    assert lab.jobs() == []


def test_replay_makes_one_new_linked_job(lab):
    job_id = lab.upload(VALID, fault=faults.AGENT_OUTAGE)
    lab.run()
    store = lab.store("operator")
    new_id, created = replay(store, job_id)
    assert (new_id, created) == (replay_id_for(job_id), True)
    assert replay(store, job_id) == (new_id, False)  # safe to ask twice
    lab.dispatch()
    lab.work()
    assert lab.job(new_id)["status"] == "COMPLETED"
    assert lab.job(new_id)["replay_of"] == job_id
    assert lab.job(job_id)["status"] == "FAILED"


def test_replay_works_in_durable_mode(durable_lab):
    job_id = durable_lab.upload(VALID, fault=faults.AGENT_OUTAGE)
    durable_lab.run()
    new_id, _ = replay(durable_lab.store("operator"), job_id)
    durable_lab.clock.advance(61)
    durable_lab.starter.reconcile()
    durable_lab.run_workflows()
    assert durable_lab.job(new_id)["status"] == "COMPLETED"


def test_only_failed_jobs_can_be_replayed(lab):
    job_id = lab.upload(VALID)
    lab.run()
    for wrong in (job_id, "unknown"):
        with pytest.raises(NotReplayable):
            replay(lab.store("operator"), wrong)


# --- time, events, stuck jobs ---


@pytest.mark.parametrize(
    ("fault", "stage"),
    [
        (None, "scheduler_wait_ms"),
        (faults.QUEUE_DELAY, "queue_wait_ms"),
        (faults.WORKER_DELAY, "worker_ms"),
        (faults.AGENT_DELAY, "agent_ms"),
    ],
)
def test_a_delay_shows_up_in_its_own_stage(lab, events, monkeypatch, fault, stage):
    seconds = [0.0]
    monkeypatch.setattr("claimslab.analysis.time.monotonic", lambda: seconds[0])

    class SlowAgent(StubAgent):
        def analyze(self, request):
            if request.fault == faults.AGENT_DELAY:
                lab.clock.advance(faults.DELAY_SECONDS)
                seconds[0] += faults.DELAY_SECONDS
            return super().analyze(request)

    lab.agent = SlowAgent(lab.blobs.read)
    lab.upload(VALID, fault=fault)
    lab.ingest()
    lab.clock.advance(2)
    if fault is None:
        lab.clock.advance(60)
    lab.dispatch()
    lab.work()
    lab.clock.advance(faults.DELAY_SECONDS)
    lab.work()
    [final] = [e for e in events("job_transition") if e["stage"] == "COMPLETED"]
    assert max(STAGES, key=lambda s: final[s]) == stage
    assert final["total_ms"] == sum(final[s] for s in STAGES)
    assert final[stage] >= 45_000


def test_slow_worker_is_slowed_once_in_both_modes(either):
    either.upload(VALID, fault=faults.WORKER_DELAY)
    either.run()
    assert either.slept == [faults.DELAY_SECONDS]


def test_retries_do_not_inflate_counts(lab, events):
    job_id = lab.upload(VALID, fault=faults.AGENT_FAILURE)
    lab.run()
    changes = events("job_transition")
    latest = max(changes, key=lambda e: e["sequence"])
    assert {e["job_id"] for e in changes} == {job_id}
    assert latest["stage"] == "COMPLETED"
    assert [e["sequence"] for e in changes] == list(range(1, len(changes) + 1))


def test_every_event_carries_the_correlation_id(either, events):
    job_id = either.upload(ABOVE)
    either.run()
    assert {e["correlation_id"] for e in events()} == {job_id}
    names = {e["event"] for e in events()}
    assert {"job_transition", "worker_started", "agent_started", "agent_finished"} <= names


def test_stuck_jobs_are_reported_once_per_job(lab, events):
    job_id = lab.upload(VALID)
    lab.ingest()
    assert lab.stuck() == 0
    lab.clock.advance(1200)
    assert lab.stuck() == 1
    assert [e["job_id"] for e in events("job_stuck")] == [job_id]
    assert [e["count"] for e in events("stuck_jobs_checked")] == [0, 1]
