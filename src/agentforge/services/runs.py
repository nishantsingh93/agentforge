"""Run submission and execution composition; no agent action bypasses the runner."""

import base64
import json
from pathlib import Path
from typing import Any

import agentforge
from agentforge.adapters.demo_patcher import DemoPatcher
from agentforge.api.discovery import DEMO_INPUTS, Discovery
from agentforge.api.schemas import (
    ArtifactReference,
    EventPage,
    RunComparison,
    RunConfiguration,
    RunCreated,
    RunDetail,
    RunPage,
    RunRequest,
)
from agentforge.core.artifacts import digest_bytes
from agentforge.core.fixtures import read_project_file
from agentforge.core.runner import SUPPORTED_CHECKS, _run_one
from agentforge.core.schemas import DIMENSIONS, RunReport
from agentforge.core.trace import canonical_json, replay_trace
from agentforge.evaluation.rubrics import Rubric, load_rubric
from agentforge.judges.base import JudgeEvaluation
from agentforge.judges.prompts import prompt_for
from agentforge.lab.seeds import Seed, load_seeds, prepare
from agentforge.providers.base import JudgeProvider
from agentforge.providers.offline import OfflineProvider
from agentforge.reporting.html_report import render_html
from agentforge.reporting.json_report import ReportDocument, load_report, read_artifact
from agentforge.reporting.run_comparison import compare_runs
from agentforge.services.store import RunStore, ServiceError, now, updated


def code_revision() -> str:
    root = Path(agentforge.__file__).parent
    files = sorted(root.rglob("*.py"))
    return digest_bytes(
        canonical_json(
            [
                (
                    str(p.relative_to(root)),
                    digest_bytes(read_project_file(root, str(p.relative_to(root)))),
                )
                for p in files
            ]
        )
    )


def cursor(value: int, scope: str) -> str:
    return base64.urlsafe_b64encode(canonical_json([value, scope])).decode().rstrip("=")


def position(token: str | None, scope: str) -> int:
    if token is None:
        return 0
    try:
        if len(token) > 128:
            raise ValueError
        value, actual = json.loads(
            base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
        )
        if type(value) is not int or not 0 <= value <= 2**63 - 1 or actual != scope:
            raise ValueError
        return value
    except (ValueError, TypeError, UnicodeError):
        raise ServiceError("INVALID_REQUEST", "Invalid pagination cursor.") from None


class RunService:
    def __init__(self, discovery: Discovery, store: RunStore) -> None:
        self.discovery = discovery
        self.store = store
        self.code = code_revision()

    def resolve(
        self, request: RunRequest
    ) -> tuple[tuple[RunConfiguration, ...], tuple[str, ...], tuple[Seed, ...], Rubric]:
        if code_revision() != self.code:
            raise ServiceError("UNAVAILABLE", "Application code changed; restart the service.")
        scenarios, options = self.discovery.snapshot()
        known = {s.id: s for s in scenarios}
        if (
            request.agent_adapter_id not in {a.id for a in options.adapters}
            or request.mode not in options.modes
            or (request.judge.provider_id, request.judge.model_id)
            not in {(m.provider_id, m.model_id) for m in options.models if m.available}
            or request.judge.rubric_id not in {r.id for r in options.rubrics if r.available}
            or any(s not in known for s in request.scenario_ids)
        ):
            raise ServiceError("INVALID_REQUEST", "Unknown or unsupported run selection.")
        if any(
            request.agent_adapter_id not in known[s].runnable_adapters for s in request.scenario_ids
        ):
            raise ServiceError(
                "UNAVAILABLE", "Selected scenario/adapter is not currently runnable."
            )
        seeds = {s.registered.scenario.id: s for s in load_seeds(self.discovery.root)}
        selected = tuple(seeds[s] for s in request.scenario_ids)
        rubric = load_rubric(self.discovery.root, request.judge.rubric_id)
        configs = []
        bindings = []
        for seed in selected:
            scenario = seed.registered.scenario
            prepared = prepare(seed)
            source = {f.path: f.content for f in prepared.snapshot.files}
            # Match the runner's source selection, including its orders.py precedence.
            expected = DEMO_INPUTS.get(scenario.id)
            if (
                expected is None
                or source.get("orders.py", source.get("service.py")) != expected[1].encode()
                or scenario.rubric != rubric.rubric_id
                or not (set(scenario.checks) | set(rubric.required_checks)) <= SUPPORTED_CHECKS
            ):
                raise ServiceError("UNAVAILABLE", "Scenario inputs changed or are unsupported.")
            config = RunConfiguration(
                schema_version="1",
                scenario_id=scenario.id,
                agent_adapter_id=request.agent_adapter_id,
                judge=request.judge,
                mode=request.mode,
                rubric_revision=rubric.revision,
                prompt_revision=digest_bytes(canonical_json([prompt_for(d) for d in DIMENSIONS])),
                fixture_revision=prepared.snapshot.digest,
                code_revision=self.code,
                model_version=request.judge.model_id,
            )
            configs.append(config)
            sandbox = self.discovery.sandbox
            assert sandbox is not None
            bindings.append(
                digest_bytes(
                    canonical_json(
                        dict(
                            configuration=config.model_dump(mode="json"),
                            scenario=scenario.model_dump(mode="json"),
                            fault=digest_bytes(seed.registered.fault),
                            profile=seed.profile.revision,
                            project=str(self.discovery.root.resolve()),
                            image=sandbox.config.image,
                            docker_host=sandbox.config.docker_host,
                            timeout=sandbox.config.timeout_seconds,
                        )
                    )
                )
            )
        return tuple(configs), tuple(bindings), selected, rubric

    def submit(self, request: RunRequest) -> RunCreated:
        request = RunRequest.model_validate_json(request.model_dump_json())
        previous = self.store.previous(request)
        if previous is not None:
            return previous
        configurations, bindings, _, _ = self.resolve(request)
        return self.store.enqueue(request, configurations, bindings)

    def detail(self, run_id: str) -> RunDetail:
        return self.store.get(run_id)

    def history(
        self,
        *,
        token: str | None = None,
        limit: int = 50,
        scenario: str | None = None,
        status: str | None = None,
    ) -> RunPage:
        if (
            not 1 <= limit <= 100
            or status not in {None, "queued", "running", "completed", "failed", "unknown"}
            or (scenario is not None and scenario not in {f"F{i:02}" for i in range(1, 11)})
        ):
            raise ServiceError("INVALID_REQUEST", "Invalid history filter or page size.")
        scope = digest_bytes(canonical_json([scenario, status]))[7:]
        items, following = self.store.page(position(token, scope), limit, scenario, status)
        return RunPage(
            schema_version="1",
            items=tuple(items),
            next_cursor=None if following is None else cursor(following, scope),
        )

    def events(self, run_id: str, *, token: str | None = None, limit: int = 50) -> EventPage:
        if not 1 <= limit <= 100:
            raise ServiceError("INVALID_REQUEST", "Invalid event page size.")
        detail = self.store.get(run_id)  # DB membership before any path resolution.
        scope = digest_bytes(run_id.encode())[7:]
        after = position(token, scope)
        try:
            data = read_artifact(self.store.artifacts, run_id, "trace.jsonl")
        except FileNotFoundError:
            if any(a.kind == "trace" for a in detail.artifacts):
                raise ServiceError("UNAVAILABLE", "Recorded trace is missing.") from None
            data = b""
        reference = next((a for a in detail.artifacts if a.kind == "trace"), None)
        if reference is not None and digest_bytes(data) != reference.revision:
            raise ServiceError("UNAVAILABLE", "Trace integrity check failed.")
        if detail.status in {"running", "unknown"} and reference is None:
            # Publish verified complete records only, never a partially appended line.
            data = data[: data.rfind(b"\n") + 1]
        records = replay_trace(data)
        if any(r.event.run_id != run_id for r in records):
            raise ServiceError("UNAVAILABLE", "Trace identity check failed.")
        selected = tuple(r.event for r in records if r.event.sequence > after)
        return EventPage(
            schema_version="1",
            run_id=run_id,
            items=selected[:limit],
            next_cursor=cursor(selected[limit - 1].sequence, scope)
            if len(selected) > limit
            else None,
        )

    def report(self, run_id: str) -> RunReport:
        detail = self.store.get(run_id)
        self.verified_document(detail)
        assert detail.report is not None
        return detail.report

    def verified_document(self, detail: RunDetail) -> ReportDocument:
        if detail.report is None:
            raise ServiceError("UNAVAILABLE", "No verified report is available.")
        # Revalidate retained artifacts rather than trust a report cached in metadata.
        document = load_report(self.store.artifacts, detail.run_id)
        actual = document.runs[0].attempt.report
        if len(document.runs) != 1 or actual is None or self.public_report(actual) != detail.report:
            raise ServiceError("UNAVAILABLE", "Report integrity check failed.")
        for ref in detail.artifacts:
            name = {
                "report_json": "report.json",
                "trace": "trace.jsonl",
                "evidence": "evidence.json",
            }.get(ref.kind)
            if (
                name
                and digest_bytes(read_artifact(self.store.artifacts, detail.run_id, name))
                != ref.revision
            ):
                raise ServiceError("UNAVAILABLE", "Artifact integrity check failed.")
        return document

    def compare(self, left_id: str, right_id: str) -> RunComparison:
        left, right = self.detail(left_id), self.detail(right_id)
        for detail in (left, right):
            if detail.report is not None:
                self.verified_document(detail)
        return compare_runs(left, right)

    def export_json(self, run_id: str) -> RunDetail:
        detail = self.detail(run_id)
        self.verified_document(detail)
        return detail

    def export_html(self, run_id: str) -> str:
        detail = self.detail(run_id)
        document = self.verified_document(detail)
        run = document.runs[0]
        # Use the public report in the existing renderer; the runtime path is private.
        public_run = run.model_copy(
            update={"attempt": run.attempt.model_copy(update={"report": detail.report})}
        )
        public_document = document.model_copy(update={"runs": (public_run,)})
        return render_html(
            public_document,
            run_record=detail.model_dump(mode="json", exclude={"report"}),
        )

    @staticmethod
    def public_report(report: RunReport) -> RunReport:
        # Socket locations are runtime configuration, not public evidence.
        payload = report.model_dump(mode="json")
        payload["config"].pop("docker_host", None)
        return RunReport.model_validate_json(json.dumps(payload))

    def execute(self, detail: RunDetail, binding: str) -> None:
        started_execution = False
        try:
            config = detail.configuration
            request = RunRequest(
                schema_version="1",
                scenario_ids=(config.scenario_id,),
                agent_adapter_id=config.agent_adapter_id,
                judge=config.judge,
                mode=config.mode,
                idempotency_key="worker-validation",
            )
            configs, bindings, seeds, rubric = self.resolve(request)
            if configs[0] != config or bindings[0] != binding:
                raise ServiceError("UNAVAILABLE", "Pinned inputs or runtime configuration changed.")
            sandbox = self.discovery.sandbox
            assert sandbox is not None
            started_execution = True
            result = _run_one(
                seed=seeds[0],
                rubric=rubric,
                runs_root=self.store.artifacts,
                run_id=detail.run_id,
                adapter=DemoPatcher(
                    "flawed" if config.agent_adapter_id.endswith("-flawed") else "correct",
                    execute=True,
                ),
                sandbox=sandbox,
                provider=OfflineProvider() if config.mode == "offline" else self.live_provider(),
                model=config.model_version,
            )
            references = []
            report = None
            usage: dict[str, Any] = dict(
                status="UNKNOWN", input_tokens=None, output_tokens=None, cost_usd=None
            )
            if result.report is not None:
                verified = load_report(self.store.artifacts, detail.run_id).runs[0].attempt.report
                if verified != result.report:
                    raise ValueError("report mismatch")
                report = self.public_report(result.report)
                for kind, name in (
                    ("report_json", "report.json"),
                    ("evidence", "evidence.json"),
                    ("trace", "trace.jsonl"),
                ):
                    data = read_artifact(self.store.artifacts, detail.run_id, name)
                    references.append(
                        ArtifactReference.model_validate_json(
                            json.dumps(
                                dict(
                                    artifact_id="artifact-"
                                    + digest_bytes((detail.run_id + name).encode())[7:],
                                    kind=kind,
                                    revision=digest_bytes(data),
                                )
                            )
                        )
                    )
                judgments = [
                    JudgeEvaluation.model_validate_json(
                        read_project_file(self.store.artifacts, f"{detail.run_id}/judge-{d}.json")
                    )
                    for d in DIMENSIONS
                ]
                if any(
                    j.result.run_id != detail.run_id or j.result not in report.judges
                    for j in judgments
                ):
                    raise ValueError("judge identity mismatch")
                # Preserve known token totals even when pricing or other totals are unknown.
                totals = {}
                for field in ("input_tokens", "output_tokens", "cost_usd"):
                    values = [getattr(j.usage, field) for j in judgments]
                    totals[field] = None if any(v is None for v in values) else sum(values)
                usage = dict(
                    status="KNOWN" if all(v is not None for v in totals.values()) else "UNKNOWN",
                    **totals,
                )
            known = sum(j.status != "UNKNOWN" for j in report.judges) if report else 0
            terminal = updated(
                detail,
                status="completed" if result.status == "completed" else "unknown",
                finished_at=now(),
                failure_reason=None
                if result.status == "completed"
                else "Execution failed or is uncertain; no retry.",
                report=None if report is None else report.model_dump(mode="json"),
                artifacts=[ref.model_dump(mode="json") for ref in references],
                usage=usage,
                judge_coverage=dict(
                    status="COMPLETE" if known == 5 else "INCOMPLETE" if known else "UNKNOWN",
                    known_dimensions=known,
                    reason=None
                    if known == 5
                    else "Missing verified judgments; inspect per-dimension report reasons.",
                ),
            )
        except Exception:
            terminal = updated(
                detail,
                status="unknown" if started_execution else "failed",
                finished_at=now(),
                failure_reason="Execution or evidence is uncertain; no retry."
                if started_execution
                else "Pre-execution validation failed; no agent action was started.",
            )
        self.store.finish(terminal, stop_group=terminal.status != "completed")

    def live_provider(self) -> JudgeProvider:
        provider = self.discovery.live_provider
        if provider is None:
            raise ServiceError("UNAVAILABLE", "Live judging is not configured.")
        return provider
