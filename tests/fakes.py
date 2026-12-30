"""A small simulated Azure. It enforces the rules that the design depends on."""

import heapq
import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from azure.core import MatchConditions
from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)

from claimslab import durable, faults
from claimslab.agent_client import StubAgent
from claimslab.analysis import Analyzer
from claimslab.blobs import BlobReader
from claimslab.identity import job_id_for, source_from_event
from claimslab.ingestion import Ingestion
from claimslab.operations import report_stuck
from claimslab.scheduled import Dispatcher, Limits, Worker
from claimslab.store import JobStore

CLAIMS = Path(__file__).resolve().parents[1] / "data" / "claims"
ACCOUNT = "https://labclaims.blob.core.windows.net"
MAX_DELIVERIES = 5


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class FakeContainer:
    """Cosmos DB: a create fails on a repeated ID, a replace fails on an old ETag."""

    def __init__(self):
        self.items = {}
        self.fail_next = None

    def create_item(self, item):
        if item["id"] in self.items:
            raise CosmosResourceExistsError(message="exists")
        return self._put(item)

    def read_item(self, item_id, partition_key):
        assert item_id == partition_key
        if item_id not in self.items:
            raise CosmosResourceNotFoundError(message="missing")
        return json.loads(self.items[item_id])

    def replace_item(self, item_id, item, etag, match_condition):
        assert match_condition is MatchConditions.IfNotModified
        if json.loads(self.items[item_id])["_etag"] != etag:
            raise CosmosAccessConditionFailedError(message="changed")
        return self._put(item)

    def query_items(self, query, parameters, enable_cross_partition_query):
        states = parameters[0]["value"]
        found = [json.loads(i) for i in self.items.values()]
        return sorted((j for j in found if j["status"] in states), key=lambda j: j["created_at"])

    def _put(self, item):
        saved = {**item, "_etag": str(uuid.uuid4())}
        self.items[item["id"]] = json.dumps(saved)
        return json.loads(self.items[item["id"]])


class FakeBlobs:
    """Blob Storage with versioning and conditional reads."""

    def __init__(self):
        self.versions = {}

    def upload(self, name, body):
        etag = "0x" + uuid.uuid4().hex[:16].upper()
        self.versions.setdefault(name, []).append(
            SimpleNamespace(name=name, etag=etag, version_id=str(uuid.uuid4()), body=body)
        )
        return etag

    def get_blob_client(self, container, name, version_id=None):
        def download_blob(etag=None, match_condition=None):
            versions = self.versions.get(name)
            if not versions:
                raise ResourceNotFoundError("missing")
            if version_id:
                [found] = [v for v in versions if v.version_id == version_id]
            else:
                found = versions[-1]
                if etag != f'"{found.etag}"':
                    raise ResourceModifiedError("changed")
            return SimpleNamespace(readall=lambda: found.body)

        return SimpleNamespace(download_blob=download_blob)

    def get_container_client(self, container):
        return SimpleNamespace(
            list_blobs=lambda name_starts_with, include: [
                v for n, vs in self.versions.items() if n.startswith(name_starts_with) for v in vs
            ]
        )


class FakeQueue:
    """Service Bus: repeats a message until it succeeds, then dead-letters it."""

    def __init__(self, clock):
        self.clock, self.dead, self.waiting, self.count = clock, [], [], 0

    def send(self, body, message_id=None, delay=0):
        self.count += 1
        entry = (self.clock() + timedelta(seconds=delay), self.count, {"body": body, "tries": 0})
        heapq.heappush(self.waiting, entry)

    def deliver(self, handler):
        """Handle everything that is due. A crash leaves the message for the next call."""
        results = []
        while self.waiting and self.waiting[0][0] <= self.clock():
            due, order, message = heapq.heappop(self.waiting)
            message["tries"] += 1
            try:
                results.append(handler(message["body"], message["tries"]))
            except faults.InjectedCrash:
                heapq.heappush(self.waiting, (due, order, message))
                results.append("crashed")
                break
            except Exception as error:
                if message["tries"] >= MAX_DELIVERIES:
                    self.dead.append({**message, "error": str(error)})
                    results.append("dead")
                else:
                    heapq.heappush(self.waiting, (due, order, message))
        return results


class Lab:
    """Upload, run the functions that would run, look at the jobs."""

    def __init__(self):
        self.clock = Clock()
        self.container, self.blob_store = FakeContainer(), FakeBlobs()
        self.uploads, self.work_queue = FakeQueue(self.clock), FakeQueue(self.clock)
        self.blobs = BlobReader(self.blob_store)
        self.agent = StubAgent(self.blobs.read)
        self.limits = Limits()
        self.slept = []
        self.on_ingested = None

    def store(self, component):
        return JobStore(self.container, component, self.clock)

    @property
    def analyzer(self):
        def sleep(seconds):
            self.slept.append(seconds)
            self.clock.advance(seconds)

        return Analyzer(self.blobs, self.agent, Decimal("5000.00"), sleep)

    def upload(self, file, fault=None, body=None, name=None):
        name = name or (f"incoming/fault/{fault}/{file}" if fault else f"incoming/{file}")
        body = body if body is not None else (CLAIMS / file).read_bytes()
        etag = self.blob_store.upload(name, body)
        event = {
            "id": str(uuid.uuid4()),
            "eventType": "Microsoft.Storage.BlobCreated",
            "eventTime": self.clock().isoformat(),
            "data": {
                "url": f"{ACCOUNT}/claims/{name}",
                "eTag": etag,
                "contentLength": len(body),
            },
        }
        self.uploads.send(json.dumps(event))
        self.last_event = json.dumps(event)
        return job_id_for(source_from_event(event["data"]["url"], etag))

    def ingest(self):
        ingestion = Ingestion(self.store("ingestion"), self.blobs, self.on_ingested)
        return self.uploads.deliver(lambda body, _tries: ingestion.handle(body))

    def dispatch(self):
        def send(item, message_id, delay):
            self.work_queue.send(item.model_dump_json(), message_id, delay)

        return Dispatcher(self.store("dispatcher"), send, self.limits).run()

    def work(self):
        worker = Worker(self.store("worker"), self.analyzer, self.limits)
        return self.work_queue.deliver(worker.handle)

    def run(self):
        self.ingest()
        self.clock.advance(60)
        self.dispatch()
        return self.work()

    def job(self, job_id):
        return self.store("test").get(job_id)

    def jobs(self):
        return [json.loads(i) for i in self.container.items.values()]

    def stuck(self, after=1200):
        return report_stuck(self.store("watchdog"), after)


class DurableLab(Lab):
    """Runs orchestrations the way Durable Functions does: from the top, after every step."""

    def __init__(self):
        super().__init__()
        self.instances = {}
        self.version = "1.0"
        self.starter = durable.Starter(self.store("starter"), self._status, self._start)
        self.on_ingested = self.starter.ensure_started

    def _status(self, instance_id):
        found = self.instances.get(instance_id)
        return found["status"] if found else None

    def _start(self, instance_id, data):
        assert instance_id not in self.instances, "started twice"
        self.instances[instance_id] = {
            "status": "Running", "input": data, "history": [], "version": self.version,
        }  # fmt: skip

    def run_workflows(self, crash_after=None, repeat=None):
        """`crash_after` loses the process after that activity; `repeat` runs it twice."""
        activities = durable.Activities(self.store("activity"), self.analyzer)
        for instance in self.instances.values():
            while instance["status"] == "Running":
                step = self._replay(instance)
                if step is None:
                    break
                kind, name, data = step
                if kind == "timer":
                    self.clock.now = max(self.clock.now, data)
                    instance["history"].append((kind, name, None))
                    continue
                result = getattr(activities, name)(data)
                if name == repeat:
                    result = getattr(activities, name)(data)
                if name == crash_after:
                    return  # the result was never recorded, so the activity will run again
                instance["history"].append((kind, name, json.loads(json.dumps(result))))

    def _replay(self, instance):
        made = []

        class Context:
            version = instance["version"]
            current_utc_datetime = self.clock().replace(microsecond=0)

            def get_input(self):
                return instance["input"]

            def set_custom_status(self, status):
                instance["custom"] = status

            def call_activity(self, name, data):
                return ("activity", name, data)

            def create_timer(self, when):
                return ("timer", "timer", when)

        workflow = durable.orchestrate(Context())
        try:
            step = next(workflow)
            for kind, name, result in instance["history"]:
                assert (kind, name) == step[:2], "the workflow is not deterministic"
                made.append(name)
                step = workflow.send(result)
            return step
        except StopIteration as done:
            instance["status"], instance["output"] = "Completed", done.value
        except ValueError:
            instance["status"] = "Failed"
        return None

    def run(self):
        self.ingest()
        self.run_workflows()
