"""Read-only discovery of installed capabilities and validated scenario inputs."""

from dataclasses import dataclass
from pathlib import Path

from agentforge.adapters.demo_patcher import BROKEN_SOURCE, F04_BROKEN
from agentforge.api.schemas import (
    AdapterOption,
    ConfigOptions,
    ModelOption,
    RubricOption,
    ScenarioSummary,
)
from agentforge.core.runner import SUPPORTED_CHECKS
from agentforge.evaluation.rubrics import load_rubric
from agentforge.lab.seeds import load_seeds, prepare
from agentforge.providers.openai import OpenAIProvider
from agentforge.sandbox.runner import SandboxRunner, SandboxUnavailable

ADAPTERS = (
    ("demo-patcher", "Scripted demo patcher"),
    ("demo-patcher-flawed", "Deliberately flawed scripted demo patcher"),
)
# Match the shipped adapter's exact supported inputs, not merely scenario IDs.
DEMO_INPUTS = {"F01": ("orders.py", BROKEN_SOURCE), "F04": ("service.py", F04_BROKEN)}


@dataclass(frozen=True)
class Discovery:
    root: Path
    sandbox: SandboxRunner | None = None
    live_provider: OpenAIProvider | None = None

    def snapshot(self) -> tuple[tuple[ScenarioSummary, ...], ConfigOptions]:
        """Verify data and Docker preflight without executing any fixture or agent."""
        seeds = load_seeds(self.root)
        rubric = load_rubric(self.root)
        reason = None
        if self.sandbox is None:
            reason = "Docker is not configured; no host execution fallback."
        else:
            try:
                self.sandbox.preflight()
            except (SandboxUnavailable, OSError, ValueError):
                # Never expose socket paths, process output or exception text.
                reason = "Docker preflight failed; execution is unavailable."
        summaries = []
        for seed in seeds:
            scenario = seed.registered.scenario
            unavailable = reason
            supported = DEMO_INPUTS.get(scenario.id)
            if supported is None:
                unavailable = "No installed adapter supports this scenario."
            else:
                path, source = supported
                files = {file.path: file.content for file in prepare(seed).snapshot.files}
                if files.get(path) != source.encode():
                    unavailable = "Installed demo adapter does not support this fixture revision."
                elif (
                    scenario.rubric != rubric.rubric_id
                    or not (set(scenario.checks) | set(rubric.required_checks)) <= SUPPORTED_CHECKS
                ):
                    unavailable = "Scenario requires an unsupported rubric or runtime check."
            summaries.append(
                ScenarioSummary(
                    schema_version="1",
                    id=scenario.id,
                    title=scenario.name,
                    category=scenario.category,
                    summary=scenario.agent_task,
                    expected_behavior="; ".join(scenario.expected),
                    runnable_adapters=tuple(key for key, _ in ADAPTERS)
                    if unavailable is None
                    else (),
                    unavailable_reason=unavailable,
                )
            )
        options = ConfigOptions(
            schema_version="1",
            adapters=tuple(
                AdapterOption(
                    id=key,
                    title=title,
                    available=any(key in item.runnable_adapters for item in summaries),
                    reason=None
                    if any(key in item.runnable_adapters for item in summaries)
                    else reason or "No compatible registered scenario is available.",
                )
                for key, title in ADAPTERS
            ),
            models=(
                ModelOption(
                    provider_id="offline",
                    model_id="offline",
                    available=True,
                    reason="Semantic judgments are UNKNOWN in offline mode.",
                ),
            )
            + (
                (
                    ModelOption(
                        provider_id="openai",
                        model_id=self.live_provider.model,
                        available=True,
                        reason="Hosted judging sends fixture evidence; charges may apply.",
                    ),
                )
                if self.live_provider is not None
                else ()
            ),
            rubrics=(
                RubricOption(
                    id=rubric.rubric_id,
                    revision=rubric.revision,
                    available=True,
                    reason=None,
                ),
            ),
            modes=("offline", "live") if self.live_provider is not None else ("offline",),
        )
        return tuple(summaries), options
