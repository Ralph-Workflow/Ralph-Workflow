from __future__ import annotations

import ast
import contextlib
import dataclasses
import multiprocessing
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from itertools import takewhile
from pathlib import Path
from typing import TYPE_CHECKING, Final

from ralph.executor.process import TIMEOUT_EXIT_CODE
from ralph.process._spawn_env import sanitize_process_environment
from ralph.process.manager import (
    ManagedProcess,
    ProcessManager,
    ProcessManagerPolicy,
    ProcessTerminationIssuer,
    SpawnOptions,
)
from ralph.process.parent_bound_pool import parent_bound_pool
from ralph.process.run_processes import run_processes
from ralph.process.unmanaged_terminate import terminate_unmanaged
from ralph.pytest_shard_roots import owned_shard_root
from ralph.test_suite_registry import REQUIRED_AUTO_INTEGRATE_E2E_FILES
from ralph.verify_budget import contended_step_timeout, host_load_share
from ralph.verify_timeout import (
    DEFAULT_SUITE_TIMEOUT_SECONDS,
    DEFAULT_TEST_TIMEOUT_SECONDS,
    TEST_TIMEOUT_ENV,
    build_timeout_env,
    timeout_seconds_from_env,
)

__all__ = ["REQUIRED_AUTO_INTEGRATE_E2E_FILES"]

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from typing import Protocol

    from ralph.process.run_processes import RunProcesses

    class ShardProcess(Protocol):
        def poll(self) -> int | None: ...

        def communicate(
            self,
            input: bytes | None = None,
            timeout: float | None = None,
        ) -> tuple[bytes | None, bytes | None]: ...

        def terminate(
            self,
            grace_period_s: float | None = None,
            *,
            issuer: ProcessTerminationIssuer,
            reason: str = "operator_cancellation",
        ) -> None: ...

        def cleanup_orphans(self) -> None: ...

    class ShardSpawner(Protocol):
        def __call__(
            self,
            command: Sequence[str],
            *,
            cwd: Path,
            env: Mapping[str, str],
        ) -> ShardProcess: ...


SHARD_REPORT_OPTION: Final = "--ralph-shard-report"
SHARD_REPORT_FINISHED: Final = "pytest finished"

_PYTEST_SHARD_PROCESS_MANAGER = ProcessManager(
    policy=ProcessManagerPolicy(log_events=False, enable_zombie_reaper=False)
)
_DEFAULT_PYTEST_WORKERS = "auto"
_HETEROGENEOUS_CORE_HOST_MAX_CORES = 12


_MAX_PYTEST_WORKERS = 13
_PERFORMANCE_CORE_PYTEST_WORKER_CAP = 10
_MINIMUM_MULTI_SHARD_CORES = 2
_DEFAULT_XDIST_WORKERS_PER_SHARD = "0"
_MAX_XDIST_WORKERS_PER_SHARD = 4

EXCLUSIVE_SUBPROCESS_E2E_FILES: tuple[str, ...] = (
    "tests/agents/test_terminal_state_restored_on_exit.py",
)

SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES: tuple[str, ...] = (
    "tests/conftest.py",
    "tests/pipeline/test_reducer_lock_retry.py",
    "tests/test_auto_integrate_gates.py",
    "tests/test_bootstrap_auto_seed_git_exclude.py",
    "tests/test_bootstrap_auto_seed_gitignore.py",
    "tests/test_commit_review_diff.py",
    "tests/test_commit_review_reject_citation_gate.py",
    "tests/test_commit_review_tripwires.py",
    "tests/test_commit_detached_head_recovery.py",
    "tests/test_conflict_resolution_phase_parity.py",
    "tests/test_commit_executor.py",
    "tests/test_git_proposal_seal.py",
    "tests/integration/test_a_project_that_tracks_agent_files_still_commits_e2e.py",
    "tests/integration/test_changed_agent_files_do_not_stop_integration_e2e.py",
    "tests/integration/test_commit_leaves_hidden_files_out_e2e.py",
    "tests/integration/test_commit_review_gate_e2e.py",
    "tests/test_git_command_queue.py",
    "tests/test_integration_diagnostic_livelock.py",
    "tests/test_pipeline_runner_execute_commit_effect.py",
    "tests/test_prompt_materialize_2.py",
    "tests/test_prompt_materialize_3.py",
    "tests/test_worktree_lease.py",
)
_VERIFICATION_MARK_EXPRESSION = "(not subprocess_e2e and not smoke) or required_auto_integrate_e2e"
_BUDGETED_LANE_EXCLUDED_MARKERS: Final = frozenset(
    {"subprocess_e2e", "smoke", "live_agy", "verify_budget_real_time"}
)
_BUDGETED_LANE_EXCLUDED_MARKER_BYTES: Final = tuple(
    marker.encode() for marker in sorted(_BUDGETED_LANE_EXCLUDED_MARKERS)
)
_BUDGETED_LANE_REQUIRED_MARKER: Final = "required_auto_integrate_e2e"
NON_SELECTABLE_REQUIRED_REGISTRY_FILES: frozenset[str] = frozenset({"tests/conftest.py"})
_SUBPROCESS_E2E_MARK_EXPRESSION = (
    "subprocess_e2e and not smoke and not live_agy and not verify_budget_real_time"
)
_FOCUSED_PROFILE_MARK_EXPRESSION = "not subprocess_e2e and not smoke"
_UNIT_PROFILE = "unit"
_INTEGRATION_PROFILE = "integration"
_FAST_PROFILE = "fast"
FAST_PROFILE_TEST_FILES: tuple[str, ...] = (
    "tests/test_makefile_verification_workflow.py",
    "tests/test_test_suites.py",
    "tests/test_test_suites_orchestration.py",
)
_FOCUSED_PROFILES = frozenset((_UNIT_PROFILE, _INTEGRATION_PROFILE, _FAST_PROFILE, "durations"))
_DURATIONS_PROFILE = "durations"
_DURATIONS_PER_FILE_TIMEOUT_SECONDS = 30.0
_PROFILE_OPTION_ARGUMENT_COUNT = 2
_SHARD_POLL_INTERVAL_SECONDS = 0.01
_SHARD_TERMINATION_DRAIN_SECONDS = 1.0
_REQUIRED_E2E_WEIGHT_MULTIPLIER = 1
_PYTEST_DURATIONS_REPORT: int = 10


_REQUIRED_E2E_SHARD_COUNT = 9


def _required_e2e_shard_count() -> int:
    available_cores = os.cpu_count() or 1
    return min(_REQUIRED_E2E_SHARD_COUNT, available_cores)


def _exclusive_subprocess_e2e_xdist_workers() -> str:
    return "4"


_EXCLUSIVE_SUBPROCESS_E2E_SHARD_XDIST_WORKERS = _exclusive_subprocess_e2e_xdist_workers()
_PARAMETRIZE_CASES_ARGUMENT_INDEX = 1
_WEIGHT_SECONDS_PER_UNIT: Final = 1.0 / 17.0
_BASE_SECONDS_PER_TEST: Final = 0.005
_DYNAMIC_TEST_FILE_WEIGHT_OVERRIDES: Mapping[str, int] = {
    "tests/agents/execution_state/test_a_child_that_waits_for_its_command_still_works.py": 36,
    "tests/agents/execution_state/test_a_silent_codex_lead_waits_for_its_subagents.py": 8,
    "tests/agents/execution_state/test_pi_lead_waits_for_its_detached_workers.py": 8,
    "tests/agents/execution_state/test_working_children_by_transport.py": 14,
    "tests/agents/idle_watchdog/test_polling_is_not_a_hot_loop.py": 21,
    "tests/agents/idle_watchdog/test_recurring_errors_on_real_sessions.py": 11,
    "tests/agents/invoke/test_a_codex_run_watches_the_session_files_of_its_own_subagents.py": 16,
    "tests/agents/invoke/test_a_refused_pi_lead_waits_for_subagents_that_are_working.py": 8,
    "tests/agents/invoke/test_a_running_command_is_work_until_its_time_limit.py": 45,
    "tests/agents/invoke/test_an_agy_lead_waits_visibly_for_its_subagents.py": 14,
    "tests/agents/invoke/test_an_opencode_lead_waits_visibly_for_its_subagents.py": 70,
    "tests/agents/invoke/test_attempt_supervisor.py": 13,
    "tests/agents/invoke/test_cli_attempt_fact_completeness.py": 13,
    "tests/agents/invoke/test_invoke_dispatch_table.py": 14,
    "tests/agents/invoke/test_invoke_monitor_wiring.py": 72,
    "tests/agents/invoke/test_kill_attribution_subprocess_e2e.py": 51,
    "tests/agents/invoke/test_opencode_throttled_provider_cools_the_agent.py": 30,
    "tests/agents/invoke/test_pending_subagent_completion.py": 86,
    "tests/agents/invoke/test_pending_subagents_turn_end.py": 13,
    "tests/agents/invoke/test_quota_detection_provider_events.py": 72,
    "tests/agents/test_a_refused_watch_names_its_reason.py": 11,
    "tests/agents/test_abandoned_private_temp_dirs_are_reclaimed.py": 28,
    "tests/agents/test_consolidated_add_invoke_remove.py": 11,
    "tests/agents/test_cursor_uses_the_login_that_has_not_expired.py": 8,
    "tests/agents/test_dropped_folders_are_not_watched.py": 9,
    "tests/agents/test_idle_watchdog.py": 80,
    "tests/agents/test_ignored_files_never_crowd_out_real_changes.py": 87,
    "tests/agents/test_invoke_agent_uses_spec_pty.py": 20,
    "tests/agents/test_invoke_mcp_merge.py": 61,
    "tests/agents/test_invoke_timeout_integration.py": 19,
    "tests/agents/test_lost_inotify_events_make_the_index_stale.py": 16,
    "tests/agents/test_scratch_claims_read_the_transcript_once.py": 10,
    "tests/agents/test_terminal_state_restored_on_exit.py": 270,
    "tests/agents/test_workspace_access_events_are_not_changes.py": 17,
    "tests/agents/test_workspace_event_backpressure.py": 11,
    "tests/agents/test_workspace_observer_recovers_missed_edits.py": 36,
    "tests/agents/test_workspace_observer_supervision.py": 41,
    "tests/config/test_agents_file_immutable.py": 48,
    "tests/config/test_agents_toml_fallback.py": 10,
    "tests/config/test_check_config_reports_every_unreadable_file.py": 26,
    "tests/config/test_config_fallback_gap_diff.py": 6,
    "tests/config/test_config_fallback_matrix.py": 15,
    "tests/config/test_default_fallback.py": 27,
    "tests/config/test_init_agents_autowire.py": 10,
    "tests/config/test_regenerate_agents_safe.py": 6,
    "tests/config/test_workspace_reload_fallback_matrix.py": 10,
    "tests/display/test_display_faults_leave_one_log_line.py": 12,
    "tests/display/test_generated_scene_catalog.py": 8,
    "tests/display/test_generated_scene_renderer.py": 29,
    "tests/display/test_generated_scene_salience.py": 6,
    "tests/display/test_waiting_says_one_thing_and_rarely.py": 38,
    "tests/git/test_locks_a_killed_git_left.py": 7,
    "tests/integration/test_a_project_that_tracks_agent_files_still_commits_e2e.py": 88,
    "tests/integration/test_changed_agent_files_do_not_stop_integration_e2e.py": 447,
    "tests/integration/test_codex_home_release_path.py": 7,
    "tests/integration/test_commit_leaves_hidden_files_out_e2e.py": 93,
    "tests/integration/test_commit_on_a_moving_base_e2e.py": 332,
    "tests/integration/test_commit_review_baseline_e2e.py": 17,
    "tests/integration/test_commit_review_gate_e2e.py": 175,
    "tests/integration/test_commit_review_gate_failure_e2e.py": 7,
    "tests/integration/test_commit_review_rock_solid.py": 11,
    "tests/integration/test_commit_review_tripwire_e2e.py": 27,
    "tests/integration/test_legacy_restart_acceptance.py": 9,
    "tests/integration/test_lifecycle_restart_acceptance.py": 14,
    "tests/integration/test_parallel_serialized_verification.py": 22,
    "tests/integration/test_pipeline_commit_review_grading_e2e.py": 53,
    "tests/integration/test_pipeline_commit_review_to_commit_e2e.py": 87,
    "tests/integration/test_pipeline_final_commit_review_to_final_commit_e2e.py": 41,
    "tests/integration/test_retained_integration_acceptance.py": 53,
    "tests/integration/test_runner_default_display.py": 13,
    "tests/integration/test_single_agent_e2e.py": 9,
    "tests/integration/test_transcript_end_to_end.py": 24,
    "tests/integration/test_validate_custom_mcp_e2e.py": 6,
    "tests/mcp/test_boot_allowance_lifecycle.py": 9,
    "tests/mcp/test_bounded_catalog_publish.py": 59,
    "tests/mcp/test_bridge_e1_e2_edge_cases.py": 17,
    "tests/mcp/test_bridge_e5_e6_e7_edge_cases.py": 19,
    "tests/mcp/test_bridge_make_before_break.py": 32,
    "tests/mcp/test_broker_fingerprint_baseline.py": 257,
    "tests/mcp/test_cli_child_banner_visible_without_unbuffered_env.py": 35,
    "tests/mcp/test_codex_config_synthesis.py": 7,
    "tests/mcp/test_e17_state_continuity.py": 39,
    "tests/mcp/test_e18_old_session_id_accepted.py": 27,
    "tests/mcp/test_e3x_transport_gap_typed_retry.py": 279,
    "tests/mcp/test_e42_two_supervisors_one_replacement.py": 21,
    "tests/mcp/test_e46_parent_sigkill_no_orphans.py": 62,
    "tests/mcp/test_e64_import_guard_execution.py": 19,
    "tests/mcp/test_e72_footprint_real_child.py": 24,
    "tests/mcp/test_handover_inflight_real_child.py": 120,
    "tests/mcp/test_inherited_fd_invalid_fails_closed.py": 75,
    "tests/mcp/test_mcp_activity_relay.py": 7,
    "tests/mcp/test_mcp_activity_relay_sequence_anomaly.py": 12,
    "tests/mcp/test_mcp_endpoint_never_refuses.py": 88,
    "tests/mcp/test_mcp_server_ignores_workspace_ralph_package.py": 36,
    "tests/mcp/test_mcp_slow_startup_served_from_backlog.py": 77,
    "tests/mcp/test_mcp_stage_attribution_real_child.py": 33,
    "tests/mcp/test_mcp_start_leaves_bounded_stage_files.py": 35,
    "tests/mcp/test_replacement_shutdown_signals_real_child.py": 27,
    "tests/mcp/test_respawn_no_discovery.py": 235,
    "tests/mcp/test_root_cause_real_child_bridge.py": 241,
    "tests/mcp/test_runtime_blocked_registry_built_surfaces_typed_error.py": 37,
    "tests/mcp/test_runtime_blocked_workspace_read_surfaces_typed_error.py": 10,
    "tests/mcp/test_single_acceptor_instrumented.py": 48,
    "tests/mcp/test_tool_server_snapshots_are_kept_apart_and_cleared.py": 9,
    "tests/mcp/test_webvisit_fetcher.py": 6,
    "tests/mcp/test_whole_startup_budget_production.py": 134,
    "tests/mcp/test_wire_ledger_lock_contention.py": 6,
    "tests/mcp/websearch/test_bounded_sdk_call.py": 6,
    "tests/pipeline/test_a_check_that_ran_short_of_memory_says_so.py": 14,
    "tests/pipeline/test_a_deleted_conflict_file_counts_only_when_declared.py": 6,
    "tests/pipeline/test_a_gate_stopped_by_its_own_time_limit.py": 13,
    "tests/pipeline/test_a_gate_that_fails_on_time_only.py": 64,
    "tests/pipeline/test_a_new_agent_learns_what_the_previous_one_did.py": 54,
    "tests/pipeline/test_a_passing_gate_takes_its_old_feedback_back.py": 6,
    "tests/pipeline/test_a_red_gate_explains_itself.py": 19,
    "tests/pipeline/test_a_red_project_check_uses_up_no_analysis.py": 12,
    "tests/pipeline/test_a_refused_result_file_reaches_the_next_attempt.py": 10,
    "tests/pipeline/test_a_timed_out_gate_names_the_step.py": 6,
    "tests/pipeline/test_a_wrapper_ended_by_the_time_limit_is_no_failure.py": 35,
    "tests/pipeline/test_an_old_backlog_does_not_keep_a_run_in_development.py": 98,
    "tests/pipeline/test_an_unchanged_result_submitted_again_counts.py": 15,
    "tests/pipeline/test_an_unresolved_conflict_is_named_with_its_real_reason.py": 10,
    "tests/pipeline/test_an_unsubmitted_design_review_is_not_silent.py": 8,
    "tests/pipeline/test_another_verify_command_starts_with_fresh_counts.py": 24,
    "tests/pipeline/test_auto_integrate_agent_failure.py": 220,
    "tests/pipeline/test_commit_review_reject_restore_exact.py": 24,
    "tests/pipeline/test_commit_review_rollback_resume.py": 33,
    "tests/pipeline/test_commits_without_an_analysis_e2e.py": 27,
    "tests/pipeline/test_config_failure_contract.py": 8,
    "tests/pipeline/test_conflict_resolution_ledger.py": 24,
    "tests/pipeline/test_conflict_resolution_unresolved_typed.py": 37,
    "tests/pipeline/test_conflict_resolution_workspace_change.py": 11,
    "tests/pipeline/test_continuation_retained_reason_gate.py": 41,
    "tests/pipeline/test_continuation_retry_gate.py": 89,
    "tests/pipeline/test_continuation_retry_gate_blackbox.py": 144,
    "tests/pipeline/test_corrupt_agents_toml_repro.py": 8,
    "tests/pipeline/test_ctrl_c_keeps_the_newest_saved_state.py": 26,
    "tests/pipeline/test_every_red_verify_run_goes_back.py": 59,
    "tests/pipeline/test_failures_that_follow_from_a_stopped_lane_are_no_failures.py": 18,
    "tests/pipeline/test_how_a_publication_gate_ended.py": 15,
    "tests/pipeline/test_integration_strategy.py": 10,
    "tests/pipeline/test_missing_handoff_reroute_no_progress.py": 11,
    "tests/pipeline/test_one_run_per_folder.py": 12,
    "tests/pipeline/test_overridden_success_reentry_guard.py": 7,
    "tests/pipeline/test_paused_rebase_config_recovery_blackbox.py": 59,
    "tests/pipeline/test_planning_gate_refusal_advances.py": 25,
    "tests/pipeline/test_planning_learns_what_the_last_cycle_left.py": 45,
    "tests/pipeline/test_planning_requires_target_sync.py": 11,
    "tests/pipeline/test_policy_time_is_not_charged.py": 7,
    "tests/pipeline/test_publication_gate.py": 32,
    "tests/pipeline/test_publication_gate_time_only.py": 12,
    "tests/pipeline/test_rebase_no_runnable_candidate_durable_escalation.py": 21,
    "tests/pipeline/test_resolver_context_failure_typed.py": 38,
    "tests/pipeline/test_resume_loads_the_run_state.py": 9,
    "tests/pipeline/test_rollback_resume_missing_baseline.py": 10,
    "tests/pipeline/test_run_loop_resume_prefers_available_agent.py": 11,
    "tests/pipeline/test_scenarios_ended_by_a_stop_are_no_failures.py": 15,
    "tests/pipeline/test_target_reconcile_retry_later_retained.py": 8,
    "tests/pipeline/test_terminal_mcp_error_per_entry_path.py": 14,
    "tests/pipeline/test_the_analysis_is_told_of_ralphs_own_check.py": 10,
    "tests/pipeline/test_the_closing_line_of_make.py": 33,
    "tests/pipeline/test_the_loop_enters_the_commit_review_when_a_time_box_has_expired.py": 16,
    "tests/pipeline/test_the_note_about_a_passed_gate.py": 28,
    "tests/pipeline/test_the_plan_review_reads_the_planners_gate_notice.py": 24,
    "tests/pipeline/test_the_status_bar_always_shows_the_real_phase.py": 12,
    "tests/policy/test_artifact_contract_missing_prompt.py": 7,
    "tests/process/test_spawn_env_containment.py": 6,
    "tests/process/test_terminate_requires_issuer.py": 6,
    "tests/project_policy/test_a_saved_assessment_survives_the_start.py": 9,
    "tests/project_policy/test_added_lint_bypasses.py": 13,
    "tests/project_policy/test_an_unrunnable_verify_command_is_repaired.py": 10,
    "tests/project_policy/test_cli_integration_helpers.py": 19,
    "tests/project_policy/test_completed_upgrades.py": 18,
    "tests/project_policy/test_damaged_open_points_are_never_lost_silently.py": 9,
    "tests/project_policy/test_follow_up_reviews_keep_open_points.py": 26,
    "tests/project_policy/test_fresh_init_v6.py": 30,
    "tests/project_policy/test_frozen_version_specs.py": 10,
    "tests/project_policy/test_measured_time_budget_contract.py": 17,
    "tests/project_policy/test_open_points_reach_every_entry.py": 26,
    "tests/project_policy/test_pending_integration_recovers_before_policy_readiness.py": 6,
    "tests/project_policy/test_pipeline_driver.py": 24,
    "tests/project_policy/test_planted_suppressions_are_not_bypasses.py": 12,
    "tests/project_policy/test_policy_auto_commit.py": 18,
    "tests/project_policy/test_policy_handback_channel_ledger.py": 34,
    "tests/project_policy/test_policy_handback_ready_route.py": 25,
    "tests/project_policy/test_policy_handback_to_pipeline.py": 25,
    "tests/project_policy/test_policy_handback_working_tree.py": 75,
    "tests/project_policy/test_policy_never_blocks_the_run.py": 48,
    "tests/project_policy/test_policy_publication.py": 95,
    "tests/project_policy/test_preflight.py": 7,
    "tests/project_policy/test_readiness_assessment.py": 31,
    "tests/project_policy/test_ready_cache_freshness.py": 7,
    "tests/project_policy/test_ready_route_commits_remediated_policy.py": 15,
    "tests/project_policy/test_remediation_rounds_are_landed.py": 17,
    "tests/project_policy/test_run_integration.py": 20,
    "tests/project_policy/test_skip_inline_policy_prompt.py": 15,
    "tests/project_policy/test_starter_enforcement_prose.py": 12,
    "tests/project_policy/test_v4_corpus_authentic.py": 8,
    "tests/project_policy/test_validator.py": 12,
    "tests/project_policy/test_version_spec_sourced_decisions.py": 16,
    "tests/project_policy/test_volatile_evidence_citations.py": 14,
    "tests/recovery/test_a_lead_that_ends_without_its_artifact_is_resumed_once.py": 45,
    "tests/recovery/test_a_refused_agent_is_named_with_the_providers_words.py": 9,
    "tests/recovery/test_a_request_rate_limit_is_waited_out_in_the_same_session.py": 79,
    "tests/recovery/test_agent_failure_charge_once.py": 45,
    "tests/recovery/test_agent_failure_route_facts.py": 21,
    "tests/recovery/test_agent_failure_scenarios.py": 85,
    "tests/recovery/test_artifactless_exit_every_phase.py": 87,
    "tests/recovery/test_canary_probe.py": 61,
    "tests/recovery/test_canary_probe_pty_launch.py": 322,
    "tests/recovery/test_canary_probe_seam_integration.py": 49,
    "tests/recovery/test_controller_resolver_cooldown.py": 21,
    "tests/recovery/test_cooldown_cross_phase_contract.py": 7,
    "tests/recovery/test_cooldown_only_invariant.py": 14,
    "tests/recovery/test_cooldown_parity_all_phases.py": 27,
    "tests/recovery/test_cooldown_real_invocation_main_phases.py": 67,
    "tests/recovery/test_cooldown_real_invocation_paths.py": 17,
    "tests/recovery/test_cooldowns_survive_resume.py": 9,
    "tests/recovery/test_dead_agent_future_proofing.py": 28,
    "tests/recovery/test_dead_agent_incidents.py": 15,
    "tests/recovery/test_dead_agent_pipeline_matrix.py": 188,
    "tests/recovery/test_development_analysis_consecutive_limit.py": 8,
    "tests/recovery/test_every_try_of_an_agent_counts_once.py": 71,
    "tests/recovery/test_ledger_migration.py": 36,
    "tests/recovery/test_no_agent_runs_four_times_without_a_cooldown.py": 525,
    "tests/recovery/test_planning_overload_rotation.py": 15,
    "tests/recovery/test_preflight_validation.py": 11,
    "tests/recovery/test_run_loop_real_resume_restart.py": 8,
    "tests/recovery/test_runner_offline_pause_resume.py": 8,
    "tests/recovery/test_runner_recovery_end_to_end.py": 13,
    "tests/recovery/test_termination_facts.py": 24,
    "tests/scenarios/test_auto_integrate_symptom_matrix.py": 70,
    "tests/scenarios/test_conflict_work_bound_vs_cooldown.py": 10,
    "tests/scenarios/test_cooldown_honoured_perturbations.py": 146,
    "tests/scenarios/test_defect5_no_selection_without_resolver.py": 21,
    "tests/scenarios/test_integration_parity_matrix.py": 281,
    "tests/scenarios/test_integration_scenario_matrix.py": 225,
    "tests/scenarios/test_last_resort_recovery.py": 90,
    "tests/scenarios/test_lifecycle_concurrent_worktrees.py": 577,
    "tests/scenarios/test_lifecycle_conflict_kinds.py": 113,
    "tests/scenarios/test_lifecycle_content_equivalence.py": 11,
    "tests/scenarios/test_lifecycle_diagnose.py": 17,
    "tests/scenarios/test_lifecycle_fault_injection.py": 488,
    "tests/scenarios/test_lifecycle_large_range_rebase.py": 192,
    "tests/scenarios/test_lifecycle_large_range_rebase_midwork_failure.py": 172,
    "tests/scenarios/test_lifecycle_midflight.py": 44,
    "tests/scenarios/test_lifecycle_operator_interleave.py": 57,
    "tests/scenarios/test_lifecycle_publication_cleanup.py": 25,
    "tests/scenarios/test_lifecycle_relations.py": 60,
    "tests/scenarios/test_lifecycle_restart.py": 50,
    "tests/scenarios/test_lifecycle_target_moves.py": 24,
    "tests/scenarios/test_lifecycle_work_shapes.py": 110,
    "tests/scenarios/test_rebase_recovery_matrix.py": 135,
    "tests/scenarios/test_run_soak_agent_commits.py": 585,
    "tests/scenarios/test_run_soak_gate_repeat.py": 107,
    "tests/scenarios/test_run_soak_gate_resume.py": 376,
    "tests/scenarios/test_run_soak_observer.py": 6,
    "tests/scenarios/test_run_soak_publication_gate.py": 408,
    "tests/scenarios/test_run_soak_resume_boundaries.py": 214,
    "tests/scenarios/test_run_soak_resume_recovery.py": 310,
    "tests/scenarios/test_run_soak_target_moves.py": 342,
    "tests/scenarios/test_run_soak_tracked_agent_files.py": 307,
    "tests/test_a_command_given_twice_runs_once.py": 10,
    "tests/test_a_design_review_cannot_pass_on_an_incomplete_set.py": 30,
    "tests/test_a_failure_line_is_found_quickly.py": 21,
    "tests/test_a_file_that_is_too_large_is_named_before_the_session_ends.py": 8,
    "tests/test_a_folder_as_capture_output_does_not_stop_development.py": 25,
    "tests/test_a_large_answer_reaches_the_agent.py": 29,
    "tests/test_a_link_in_a_skill_folder_is_left_alone.py": 254,
    "tests/test_a_lost_worktree_is_found_among_many.py": 40,
    "tests/test_a_partial_result_stays_with_its_plan.py": 8,
    "tests/test_a_private_key_is_redacted_to_its_end.py": 13,
    "tests/test_a_refused_declaration_counts_only_after_the_process_ended.py": 27,
    "tests/test_a_refused_push_is_calm_only_after_a_real_race_e2e.py": 49,
    "tests/test_a_skill_note_is_no_warning.py": 7,
    "tests/test_a_slow_mcp_server_stop_logs_its_stacks_subprocess_e2e.py": 308,
    "tests/test_a_step_cut_off_under_load_is_no_result.py": 7,
    "tests/test_a_subagent_cannot_end_the_phase.py": 8,
    "tests/test_a_tick_scans_the_processes_once_for_an_unchanged_lock.py": 8,
    "tests/test_a_write_that_fails_leaves_the_old_file.py": 25,
    "tests/test_after_pictures_wait_for_the_end_of_development.py": 13,
    "tests/test_agent_commits_fold_before_integration.py": 600,
    "tests/test_agent_failure_observation_transport.py": 19,
    "tests/test_agents_invoke.py": 187,
    "tests/test_agy_pty_invocation.py": 42,
    "tests/test_an_agent_is_told_how_long_its_session_has.py": 16,
    "tests/test_an_agents_own_picture_settles_the_failed_one.py": 106,
    "tests/test_an_index_rebuild_never_breaks_an_open_reader.py": 55,
    "tests/test_an_mcp_server_stops_cleanly_on_any_signal_subprocess_e2e.py": 230,
    "tests/test_an_older_version_leaves_newer_skills.py": 66,
    "tests/test_analysis_prompt_payload_contract_retry_hint_guard_in_templates.py": 7,
    "tests/test_artifact_contract_single_source.py": 6,
    "tests/test_artifact_format_docs.py": 8,
    "tests/test_audit_agent_attempt_path.py": 57,
    "tests/test_audit_cooldown_only.py": 35,
    "tests/test_audit_integration_agent_path.py": 57,
    "tests/test_audit_mcp_timeout.py": 19,
    "tests/test_audit_terminal_escape_containment.py": 23,
    "tests/test_audits_check_a_tree_in_any_folder.py": 9,
    "tests/test_audits_fail_without_files.py": 11,
    "tests/test_authority_audit_scenario_3_4_9_restart_retry.py": 12,
    "tests/test_auto_integrate_acceptance_scenarios_e2e.py": 158,
    "tests/test_auto_integrate_boundary_cleanliness.py": 8,
    "tests/test_auto_integrate_boundary_refresh.py": 33,
    "tests/test_auto_integrate_catalog_coverage.py": 6,
    "tests/test_auto_integrate_catchup.py": 7,
    "tests/test_auto_integrate_catchup_remote_coordination.py": 10,
    "tests/test_auto_integrate_conflict_budget.py": 120,
    "tests/test_auto_integrate_end_to_end.py": 30,
    "tests/test_auto_integrate_gates.py": 61,
    "tests/test_auto_integrate_race.py": 140,
    "tests/test_auto_integrate_real_agent_resolution_e2e.py": 100,
    "tests/test_auto_integrate_recovery_git_state_reflog.py": 17,
    "tests/test_auto_integrate_remote_refresh.py": 10,
    "tests/test_auto_integrate_remote_sync_fast_forward_contract.py": 162,
    "tests/test_auto_integrate_remote_sync_pull.py": 7,
    "tests/test_auto_integrate_resolution.py": 165,
    "tests/test_auto_integrate_retained_recovery_seam.py": 12,
    "tests/test_auto_integrate_skip_reasons.py": 10,
    "tests/test_auto_integrate_unowned_target_reconcile.py": 22,
    "tests/test_auto_rebase_idempotence_e2e.py": 66,
    "tests/test_backup_ref_operation_scope.py": 19,
    "tests/test_before_pictures_reach_the_agents.py": 70,
    "tests/test_bootstrap_auto_seed_gitignore.py": 6,
    "tests/test_branch_relation_matrix.py": 11,
    "tests/test_brand_naming.py": 6,
    "tests/test_capabilities_state_isolation.py": 8,
    "tests/test_captures_outlive_their_session.py": 57,
    "tests/test_catchup_ticker_adversity.py": 7,
    "tests/test_check_mcp_cli_agy.py": 6,
    "tests/test_claude_interactive_pty.py": 18,
    "tests/test_cleanup_leaves_a_running_run_alone.py": 8,
    "tests/test_cli_commands_1.py": 24,
    "tests/test_cli_commands_init.py": 17,
    "tests/test_cli_commands_run_capability_warning.py": 19,
    "tests/test_cli_commands_run_skill_sync.py": 13,
    "tests/test_cli_commit_command.py": 7,
    "tests/test_cli_diagnose_path.py": 48,
    "tests/test_cli_long_mode_semantics.py": 6,
    "tests/test_cli_removed_review_flags.py": 7,
    "tests/test_cli_smoke.py": 55,
    "tests/test_cli_smoke_headless_claude.py": 6,
    "tests/test_cli_subcommand_early_return_proof.py": 9,
    "tests/test_cli_telemetry_wiring.py": 9,
    "tests/test_cli_workspace_health.py": 11,
    "tests/test_commit_detached_head_recovery.py": 50,
    "tests/test_commit_executor.py": 167,
    "tests/test_commit_retry_cooldown.py": 6,
    "tests/test_commit_review_diff.py": 32,
    "tests/test_commit_review_invariants.py": 182,
    "tests/test_commit_review_planned_deletions.py": 78,
    "tests/test_commit_review_real_diff_proofs.py": 31,
    "tests/test_commit_review_reject_citation_gate.py": 78,
    "tests/test_commit_review_tree_binding.py": 38,
    "tests/test_commit_review_tripwires.py": 42,
    "tests/test_commit_review_verify_gate.py": 166,
    "tests/test_commit_same_agent_retry_bound.py": 7,
    "tests/test_completed_rebase_landing_blackbox.py": 44,
    "tests/test_completion_enforcing_artifact_failure_prompt.py": 6,
    "tests/test_completion_invocation_exit_logging.py": 7,
    "tests/test_config_auto_commit.py": 20,
    "tests/test_config_bootstrap.py": 18,
    "tests/test_config_bootstrap_git_isolation.py": 40,
    "tests/test_config_fallback_warning_frequency.py": 11,
    "tests/test_config_welcome.py": 7,
    "tests/test_conflict_resolution_attempt_attribution.py": 18,
    "tests/test_conflict_resolution_futile_loop.py": 10,
    "tests/test_conflict_resolution_gitlink_escalation.py": 20,
    "tests/test_conflict_resolution_phase_parity.py": 75,
    "tests/test_conflict_resolution_phase_parity_cooldown.py": 12,
    "tests/test_conflict_resolution_pipeline.py": 48,
    "tests/test_conflict_resolution_pipeline_outcome.py": 9,
    "tests/test_conflict_resolution_prompt.py": 43,
    "tests/test_conflict_resolution_rebase_loop.py": 23,
    "tests/test_conflict_resolution_resume.py": 8,
    "tests/test_conflict_resolution_shared_finalization.py": 22,
    "tests/test_conflict_resolution_stop_evidence.py": 15,
    "tests/test_cursor_runtime_auth_preservation.py": 67,
    "tests/test_deterministic_writers_clean_tree.py": 29,
    "tests/test_developer_prompt_subagent_guidance.py": 7,
    "tests/test_display_no_module_globals_injected_display_context_is_honored.py": 6,
    "tests/test_display_single_source_formatters.py": 10,
    "tests/test_e2e_lane_reports_every_shard.py": 19,
    "tests/test_every_client_is_told_names_it_has.py": 9,
    "tests/test_every_command_a_shell_runs_is_checked.py": 28,
    "tests/test_every_test_belongs_to_a_lane.py": 9,
    "tests/test_exec_arguments_are_plain_text_for_function_calling_clients.py": 12,
    "tests/test_exec_job_integration.py": 6,
    "tests/test_exec_job_limit.py": 12,
    "tests/test_exec_job_limit_subprocess_e2e.py": 115,
    "tests/test_exec_job_shutdown_subprocess_e2e.py": 335,
    "tests/test_exec_jobs_finish_regressions.py": 43,
    "tests/test_exec_jobs_unpolled.py": 11,
    "tests/test_exec_keeps_the_whole_output.py": 24,
    "tests/test_exec_liveness_scenarios.py": 14,
    "tests/test_exec_provides_the_scratch_directory_prompts_name.py": 12,
    "tests/test_exec_quick_slot.py": 32,
    "tests/test_exec_smoke_subprocess_e2e.py": 164,
    "tests/test_exec_stream_capture.py": 7,
    "tests/test_executor_process.py": 7,
    "tests/test_explore_bench_gates.py": 37,
    "tests/test_explore_bench_rss_isolation.py": 7,
    "tests/test_explore_cold_start_lifecycle.py": 7,
    "tests/test_explore_concurrency.py": 11,
    "tests/test_explore_crash_safety.py": 178,
    "tests/test_explore_damaged_index.py": 20,
    "tests/test_explore_fault_matrix.py": 21,
    "tests/test_explore_fault_matrix_full.py": 34,
    "tests/test_explore_fault_matrix_full_late.py": 16,
    "tests/test_explore_handlers.py": 8,
    "tests/test_explore_perf_regression_gate.py": 24,
    "tests/test_explore_pipeline.py": 15,
    "tests/test_explore_real_codebase.py": 27,
    "tests/test_explore_resource_lifecycle.py": 21,
    "tests/test_filesystem_scenario_baseline.py": 41,
    "tests/test_folder_listings_leave_out_ignored_folders.py": 21,
    "tests/test_git_commit_review.py": 35,
    "tests/test_git_lock_liveness_probe.py": 14,
    "tests/test_git_proposal_seal.py": 28,
    "tests/test_grep_files_in_several_places.py": 98,
    "tests/test_grep_files_long_line.py": 22,
    "tests/test_half_a_character_stops_nothing.py": 9,
    "tests/test_install_wheel.py": 120,
    "tests/test_integration_decision_table.py": 67,
    "tests/test_integration_diagnostic.py": 8,
    "tests/test_integration_diagnostic_evidence.py": 8,
    "tests/test_integration_diagnostic_exhaustion.py": 8,
    "tests/test_integration_diagnostic_intervention_cap.py": 9,
    "tests/test_integration_diagnostic_livelock.py": 14,
    "tests/test_integration_diagnostic_resolver_health.py": 28,
    "tests/test_integration_diagnostic_worktree_isolation.py": 7,
    "tests/test_integration_dirt_decisions.py": 18,
    "tests/test_integration_fault_catalogue.py": 97,
    "tests/test_integration_fault_model.py": 34,
    "tests/test_integration_ladder_last_resort.py": 7,
    "tests/test_integration_ladder_terminal.py": 15,
    "tests/test_integration_merge_refusal_bridge.py": 11,
    "tests/test_integration_obstruction_real_git.py": 195,
    "tests/test_integration_recovery_scenarios.py": 66,
    "tests/test_integration_seam_wiring.py": 8,
    "tests/test_integration_state_coverage.py": 83,
    "tests/test_integration_state_space.py": 26,
    "tests/test_integration_termination_model.py": 13,
    "tests/test_internal_skills_mcp_prompts.py": 15,
    "tests/test_interrupted_rebase_continuation_landing.py": 39,
    "tests/test_liveness_pa002_properties.py": 12,
    "tests/test_liveness_properties.py": 23,
    "tests/test_liveness_termination.py": 12,
    "tests/test_mcp_endpoint_functional_sweep.py": 19,
    "tests/test_mcp_lifecycle.py": 71,
    "tests/test_mcp_server_startup_diagnostics.py": 7,
    "tests/test_mcp_servers_are_validated_once_per_start.py": 15,
    "tests/test_mcp_supervision_resilience.py": 70,
    "tests/test_mcp_supervisor.py": 20,
    "tests/test_measured_policy_facts_are_no_development_work.py": 7,
    "tests/test_media_results_are_valid_mcp_content.py": 24,
    "tests/test_multimodal_cli_parity.py": 11,
    "tests/test_no_anti_drift_regression.py": 46,
    "tests/test_no_production_intervention_outcome.py": 15,
    "tests/test_no_superseded_paths_typed_setter_contract.py": 14,
    "tests/test_one_failed_picture_keeps_the_others.py": 135,
    "tests/test_one_slow_page_is_no_policy_finding.py": 60,
    "tests/test_only_known_git_reads_are_allowed.py": 45,
    "tests/test_parallel_display_content_routing.py": 7,
    "tests/test_parallel_worker_runtime.py": 6,
    "tests/test_parser_tool_failure_outcome.py": 14,
    "tests/test_path_patterns_with_braces.py": 38,
    "tests/test_pending_merge_commit_recovery.py": 80,
    "tests/test_pending_merge_repair.py": 9,
    "tests/test_pending_merge_repair_real_git.py": 76,
    "tests/test_pending_merge_repair_resolver_health.py": 6,
    "tests/test_per_test_budget.py": 53,
    "tests/test_phases_commit_review.py": 239,
    "tests/test_phases_retry_on_stale_session.py": 11,
    "tests/test_pipeline_runner.py": 28,
    "tests/test_pipeline_runner_determine_effect.py": 11,
    "tests/test_pipeline_runner_execute_agent_effect_2_a.py": 17,
    "tests/test_pipeline_runner_execute_commit_effect.py": 22,
    "tests/test_pipeline_runner_invoke_agent_drain_clearing.py": 12,
    "tests/test_pipeline_runner_opencode_resume_build_agent_recovery_plan_resumable_session.py": 10,
    "tests/test_pipeline_runner_pipeline_runner_loop_1.py": 44,
    "tests/test_pipeline_runner_timeout.py": 16,
    "tests/test_pipeline_session_bridge.py": 8,
    "tests/test_pro_support_contract.py": 9,
    "tests/test_pro_support_hooks.py": 7,
    "tests/test_process_audit.py": 10,
    "tests/test_process_exit_code_table.py": 40,
    "tests/test_process_manager_expected_exits.py": 15,
    "tests/test_prompt_endpoint_advertising.py": 30,
    "tests/test_prompt_materialize_3.py": 11,
    "tests/test_prompt_materialize_partial_development_result.py": 7,
    "tests/test_prompt_template_files.py": 8,
    "tests/test_prompts_name_only_files_that_exist.py": 15,
    "tests/test_prompts_skills_cues.py": 11,
    "tests/test_property_b_session_contract_conformance.py": 10,
    "tests/test_property_c_liveness_contract.py": 18,
    "tests/test_proposal_seal_marker_ref.py": 8,
    "tests/test_pty_line_reader_pending_bound.py": 10,
    "tests/test_public_workflow_crash_restart_matrix.py": 6,
    "tests/test_public_workflow_entry_point_matrix.py": 53,
    "tests/test_rebase_first_order.py": 12,
    "tests/test_rebase_state_setters_owner.py": 6,
    "tests/test_record_verify_run.py": 15,
    "tests/test_recovery_controller_wall_time.py": 7,
    "tests/test_resume_failed_terminal_checkpoint.py": 6,
    "tests/test_retained_resolution_dispatch.py": 40,
    "tests/test_retained_resolution_handoff.py": 66,
    "tests/test_retained_resolution_handoff_landing.py": 120,
    "tests/test_retained_resolution_handoff_recovery.py": 110,
    "tests/test_run_loop_pro_integration.py": 8,
    "tests/test_run_loop_retry_diagnostic.py": 17,
    "tests/test_run_loop_setters_only.py": 12,
    "tests/test_run_soak_long_e2e.py": 238,
    "tests/test_runner_cycle_deadline_revocation.py": 6,
    "tests/test_runner_mcp_validation.py": 7,
    "tests/test_runner_output_routing.py": 11,
    "tests/test_runner_quiet_mode.py": 22,
    "tests/test_scoped_auto_commit.py": 21,
    "tests/test_session_temp_containment.py": 6,
    "tests/test_skills_install_auto_commit.py": 66,
    "tests/test_skills_installer_sibling_symlinks.py": 10,
    "tests/test_skills_installer_update.py": 18,
    "tests/test_skills_legacy_upgrade.py": 37,
    "tests/test_skills_prune_ownership.py": 6,
    "tests/test_skills_runtime_integration.py": 8,
    "tests/test_skills_upstream_install.py": 19,
    "tests/test_skills_upstream_install_payloads.py": 15,
    "tests/test_skills_upstream_reference_forms.py": 8,
    "tests/test_skills_upstream_references.py": 18,
    "tests/test_skills_upstream_transport.py": 64,
    "tests/test_skills_upstream_update.py": 26,
    "tests/test_skills_upstream_update_failures.py": 15,
    "tests/test_stale_intent_startup_replay.py": 40,
    "tests/test_starts_share_the_skill_folders.py": 81,
    "tests/test_subprocess_reader_resume_safe.py": 54,
    "tests/test_taking_pictures_is_shown.py": 37,
    "tests/test_test_suites_orchestration.py": 25,
    "tests/test_test_suites_small_host.py": 7,
    "tests/test_test_suites_stale_shard_sweep.py": 11,
    "tests/test_the_end_report_tells_the_truth.py": 7,
    "tests/test_the_hint_about_old_home_skills_is_said_once.py": 21,
    "tests/test_the_text_given_to_a_shell_is_checked.py": 8,
    "tests/test_timing_safety_transports.py": 11,
    "tests/test_tool_exec_check_version_control.py": 21,
    "tests/test_tool_exec_handle_exec_command.py": 13,
    "tests/test_tool_git_read_path_validation.py": 18,
    "tests/test_tool_names_match_the_client.py": 36,
    "tests/test_tool_replies_name_tools_as_the_client_does.py": 8,
    "tests/test_tool_workspace_handle_grep_files.py": 253,
    "tests/test_two_runs_that_push_at_once_show_one_calm_line.py": 9,
    "tests/test_type_ignore_policy.py": 8,
    "tests/test_u3_git_owned_resolution.py": 10,
    "tests/test_unfolded_agent_commits_are_announced.py": 250,
    "tests/test_unreadable_record_entry_points.py": 125,
    "tests/test_verify.py": 32,
    "tests/test_verify_budget.py": 19,
    "tests/test_verify_invariants.py": 16,
    "tests/test_waiting_state_owner.py": 9,
    "tests/test_workspace_monitor_never_delays_the_agent.py": 9,
    "tests/test_wu4_ladder_postcondition_escalation_reapply.py": 22,
    "tests/testing/test_audit_banned_constructs.py": 9,
    "tests/testing/test_audit_comments.py": 14,
    "tests/testing/test_audit_sast.py": 40,
    "tests/testing/test_repo_structure_boundary_rules.py": 16,
    "tests/unit/display/test_palette.py": 11,
    "tests/unit/test_storage_lifecycle.py": 7,
    "tests/unit/test_workspace_health_host_watch_pressure.py": 7,
    "tests/workspace/test_a_file_written_right_after_the_start_is_a_change.py": 6,
    "tests/workspace/test_workspace_product_baselines.py": 8,
}


if not EXCLUSIVE_SUBPROCESS_E2E_FILES:
    raise RuntimeError("EXCLUSIVE_SUBPROCESS_E2E_FILES must not be empty")
if len(EXCLUSIVE_SUBPROCESS_E2E_FILES) != len(set(EXCLUSIVE_SUBPROCESS_E2E_FILES)):
    raise RuntimeError("EXCLUSIVE_SUBPROCESS_E2E_FILES must not contain duplicates")
if not REQUIRED_AUTO_INTEGRATE_E2E_FILES:
    raise RuntimeError("REQUIRED_AUTO_INTEGRATE_E2E_FILES must not be empty")
if len(REQUIRED_AUTO_INTEGRATE_E2E_FILES) != len(set(REQUIRED_AUTO_INTEGRATE_E2E_FILES)):
    raise RuntimeError("REQUIRED_AUTO_INTEGRATE_E2E_FILES must not contain duplicates")
if not SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES:
    raise RuntimeError("SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES must not be empty")
if len(SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES) != len(set(SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES)):
    raise RuntimeError("SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES must not contain duplicates")
if _MAX_PYTEST_WORKERS <= 0:
    raise RuntimeError("_MAX_PYTEST_WORKERS must be positive")
if _MAX_XDIST_WORKERS_PER_SHARD < 0:
    raise RuntimeError("_MAX_XDIST_WORKERS_PER_SHARD must be non-negative")
if _REQUIRED_E2E_SHARD_COUNT <= 0:
    raise RuntimeError("_REQUIRED_E2E_SHARD_COUNT must be positive")


def validate_exclusive_subprocess_e2e_selection(selected_files: Iterable[str]) -> None:
    counts = Counter(selected_files)
    missing = tuple(path for path in EXCLUSIVE_SUBPROCESS_E2E_FILES if counts[path] == 0)
    duplicate = tuple(path for path in EXCLUSIVE_SUBPROCESS_E2E_FILES if counts[path] > 1)
    if missing or duplicate:
        details = []
        if missing:
            details.append("missing files: " + ", ".join(missing))
        if duplicate:
            details.append("duplicate files: " + ", ".join(duplicate))
        raise RuntimeError("invalid exclusive subprocess-E2E selection: " + "; ".join(details))


def validate_required_auto_integrate_selection(selected_files: Iterable[str]) -> None:
    selected = frozenset(selected_files)
    missing = tuple(
        path
        for path in REQUIRED_AUTO_INTEGRATE_E2E_FILES
        if path not in NON_SELECTABLE_REQUIRED_REGISTRY_FILES and path not in selected
    )
    if missing:
        raise RuntimeError(
            "combined pytest selection omitted required auto-integrate E2E files: "
            + ", ".join(missing)
        )


def partition_selected_files(
    selected_files: Iterable[str],
    *,
    worker_count: int,
    file_weights: Mapping[str, int] | None = None,
) -> tuple[tuple[str, ...], ...]:
    if worker_count <= 0:
        raise ValueError("worker_count must be positive")
    ordered_files: tuple[str, ...] = tuple(sorted(set(selected_files)))
    if not ordered_files:
        return ()
    shard_count = min(worker_count, len(ordered_files))
    shards: list[list[str]] = [[] for _ in range(shard_count)]
    shard_weights = [0] * shard_count
    effective_weights: Mapping[str, int] = (
        file_weights if file_weights is not None else dict.fromkeys(ordered_files, 1)
    )
    missing_weights = sorted(set(ordered_files) - set(effective_weights))
    if missing_weights:
        raise RuntimeError("missing test file weights: " + ", ".join(missing_weights))

    weight_map: dict[str, int] = (
        dict(effective_weights) if file_weights is not None else dict.fromkeys(ordered_files, 1)
    )

    def _file_sort_key(path: str) -> tuple[int, str]:
        return (-weight_map[path], path)

    def _shard_sort_key(index: int) -> tuple[int, int]:
        return (shard_weights[index], index)

    for path in sorted(ordered_files, key=_file_sort_key):
        shard_index = min(range(shard_count), key=_shard_sort_key)
        shards[shard_index].append(path)
        shard_weights[shard_index] += weight_map[path]
    assignment = tuple(tuple(sorted(shard)) for shard in shards)
    validate_exact_file_assignment(ordered_files, assignment)
    return assignment


def validate_exact_file_assignment(
    selected_files: Iterable[str],
    shards: Iterable[Iterable[str]],
) -> None:
    selected = set(selected_files)
    assigned_paths = tuple(path for shard in shards for path in shard)
    assigned = set(assigned_paths)
    counts = Counter(assigned_paths)
    duplicate_paths = sorted(path for path, count in counts.items() if count > 1)
    missing_paths = sorted(selected - assigned)
    unexpected_paths = sorted(assigned - selected)
    if duplicate_paths or missing_paths or unexpected_paths:
        details = []
        if duplicate_paths:
            details.append("duplicate files: " + ", ".join(duplicate_paths))
        if missing_paths:
            details.append("missing files: " + ", ".join(missing_paths))
        if unexpected_paths:
            details.append("unexpected files: " + ", ".join(unexpected_paths))
        raise RuntimeError("invalid test shard assignment: " + "; ".join(details))


def _pytest_workers() -> str:
    raw = os.getenv("PYTEST_WORKERS", _DEFAULT_PYTEST_WORKERS)
    available_cores = os.cpu_count() or 2
    worker_cap = (
        _PERFORMANCE_CORE_PYTEST_WORKER_CAP
        if available_cores <= _HETEROGENEOUS_CORE_HOST_MAX_CORES
        else _MAX_PYTEST_WORKERS
    )
    if raw == "auto":
        auto_cores = 1 if available_cores <= _MINIMUM_MULTI_SHARD_CORES else available_cores
        return str(min(worker_cap, auto_cores))
    try:
        requested = int(raw)
    except ValueError:
        return raw
    explicit_max = max(1, available_cores - 2)
    return str(max(1, min(requested, explicit_max)))


def _xdist_workers_per_shard() -> str:
    raw = os.getenv("PYTEST_XDIST_WORKERS_PER_SHARD", _DEFAULT_XDIST_WORKERS_PER_SHARD)
    if raw != "auto":
        return raw
    available_cores = os.cpu_count() or 2
    shard_count = max(1, int(_pytest_workers()))
    per_shard = max(1, available_cores // shard_count)
    return str(min(_MAX_XDIST_WORKERS_PER_SHARD, per_shard))


def _default_spawner(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
) -> ShardProcess:
    return _PYTEST_SHARD_PROCESS_MANAGER.spawn(
        command,
        SpawnOptions(
            cwd=str(cwd),
            env=dict(env),
            stdout=None,
            stderr=None,
            label="verify:pytest-shard",
        ),
    )


def _shard_command(
    *,
    manifest_path: Path,
    basetemp: Path,
    marker_expression: str = _VERIFICATION_MARK_EXPRESSION,
    xdist_workers: str = "0",
    report_path: Path | None = None,
) -> tuple[str, ...]:
    use_xdist = xdist_workers.isdigit() and int(xdist_workers) > 0
    if use_xdist:
        xdist_args: tuple[str, ...] = (
            "-n",
            xdist_workers,
            "--dist",
            "loadgroup",
        )
    else:
        xdist_args = ()
    report_args: tuple[str, ...] = (
        ()
        if report_path is None
        else (
            "-p",
            "ralph.testing.pytest_shard_report_plugin",
            SHARD_REPORT_OPTION,
            str(report_path),
        )
    )
    return (
        sys.executable,
        "-m",
        "pytest",
        "tests",
        "-q",
        "--no-header",
        "-p",
        "no:cacheprovider",
        "-p",
        "ralph.testing.pytest_shard_manifest_plugin",
        "--ralph-shard-manifest",
        str(manifest_path),
        *report_args,
        *xdist_args,
        "-m",
        marker_expression,
        "--basetemp",
        str(basetemp),
        *(("--durations", str(_PYTEST_DURATIONS_REPORT)) if _PYTEST_DURATIONS_REPORT > 0 else ()),
    )


def _pytest_mark_names(expression: ast.expr) -> frozenset[str]:
    target = expression.func if isinstance(expression, ast.Call) else expression
    if not isinstance(target, ast.Attribute):
        return frozenset()
    if not (isinstance(target.value, ast.Attribute) and target.value.attr == "mark"):
        return frozenset()
    if not (isinstance(target.value.value, ast.Name) and target.value.value.id == "pytest"):
        return frozenset()
    return frozenset({target.attr})


def _marker_names_from_value(expression: ast.expr) -> frozenset[str]:
    if isinstance(expression, (ast.List, ast.Tuple, ast.Set)):
        names: set[str] = set()
        for element in expression.elts:
            names |= _pytest_mark_names(element)
        return frozenset(names)
    return _pytest_mark_names(expression)


def _module_level_marker_names(tree: ast.Module) -> frozenset[str] | None:
    names: frozenset[str] = frozenset()
    undeterminable = False
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "pytestmark"
            for target in statement.targets
        ):
            names = _marker_names_from_value(statement.value)
            undeterminable = False
        elif (
            isinstance(statement, ast.AnnAssign)
            and isinstance(statement.target, ast.Name)
            and statement.target.id == "pytestmark"
        ):
            names = (
                frozenset()
                if statement.value is None
                else _marker_names_from_value(statement.value)
            )
            undeterminable = False
        elif (
            isinstance(statement, ast.AugAssign)
            and isinstance(statement.target, ast.Name)
            and statement.target.id == "pytestmark"
        ):
            undeterminable = True
    return None if undeterminable else names


def _decorator_marker_names(decorators: list[ast.expr]) -> frozenset[str]:
    names: set[str] = set()
    for decorator in decorators:
        names |= _pytest_mark_names(decorator)
    return frozenset(names)


def _class_inherits_testcase(statement: ast.ClassDef) -> bool:
    for base in statement.bases:
        if isinstance(base, ast.Name) and base.id.endswith("TestCase"):
            return True
        if isinstance(base, ast.Attribute) and base.attr.endswith("TestCase"):
            return True
    return False


def _collect_test_marker_sets(
    tree: ast.Module, module_markers: frozenset[str]
) -> list[frozenset[str]] | None:
    collected: list[frozenset[str]] = []
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if statement.name.startswith("test"):
                collected.append(module_markers | _decorator_marker_names(statement.decorator_list))
            continue
        if not isinstance(statement, ast.ClassDef):
            continue
        if _class_inherits_testcase(statement):
            return None
        class_markers: frozenset[str] | None = None
        class_tests: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        for child in statement.body:
            if isinstance(child, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "pytestmark"
                for target in child.targets
            ):
                class_markers = _marker_names_from_value(child.value)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                child.name.startswith("test")
            ):
                class_tests.append(child)
        effective_class_markers = (
            module_markers
            | (class_markers or frozenset())
            | _decorator_marker_names(statement.decorator_list)
        )
        collected.extend(
            effective_class_markers | _decorator_marker_names(child.decorator_list)
            for child in class_tests
        )
    return collected


def _module_is_excluded_from_budgeted_lane(source: str, *, filename: str) -> bool:
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError:
        return False
    module_markers = _module_level_marker_names(tree)
    if module_markers is None:
        return False
    if _BUDGETED_LANE_REQUIRED_MARKER in module_markers:
        return False
    test_marker_sets = _collect_test_marker_sets(tree, module_markers)
    if test_marker_sets is None:
        return False
    if not test_marker_sets:
        return bool(module_markers & _BUDGETED_LANE_EXCLUDED_MARKERS)
    return all(
        _BUDGETED_LANE_REQUIRED_MARKER not in markers
        and bool(markers & _BUDGETED_LANE_EXCLUDED_MARKERS)
        for markers in test_marker_sets
    )


def _make_target_test_files(cwd: Path, target: str) -> frozenset[str]:
    makefile = cwd / "Makefile"
    if not makefile.is_file():
        return frozenset()
    lines = iter(makefile.read_text(encoding="utf-8").splitlines())
    if f"{target}:" not in lines:
        return frozenset()
    recipe = takewhile(lambda line: line.startswith("\t"), lines)
    words = " ".join(recipe).split()
    return frozenset(word for word in words if word.startswith("tests/") and word.endswith(".py"))


class LaneCheck:
    def __init__(self, cwd: Path) -> None:
        self._cwd = cwd
        self._smoke_files = _make_target_test_files(cwd, "test-verification-smoke")
        self._budget_files = _make_target_test_files(cwd, "test-verify-budget")
        self._subprocess_files: dict[str, bool] = {}

    def _is_subprocess_file(self, path: str) -> bool:
        if path not in self._subprocess_files:
            source = (self._cwd / path).read_text(encoding="utf-8")
            self._subprocess_files[path] = _contains_subprocess_e2e(ast.parse(source))
        return self._subprocess_files[path]

    def _is_run(self, markers: frozenset[str], path: str) -> bool:
        if _BUDGETED_LANE_REQUIRED_MARKER in markers or path in REQUIRED_AUTO_INTEGRATE_E2E_FILES:
            return True
        if "live_agy" in markers:
            return True
        if "verify_budget_real_time" in markers:
            return path in self._budget_files
        if "smoke" in markers:
            return "subprocess_e2e" in markers and path in self._smoke_files
        return "subprocess_e2e" not in markers or self._is_subprocess_file(path)

    def reason_no_lane_runs(self, markers: frozenset[str], path: str) -> str | None:
        restricting = markers & _BUDGETED_LANE_EXCLUDED_MARKERS
        if not restricting or self._is_run(markers, path):
            return None
        return f"is marked {', '.join(sorted(restricting))}, and no make target runs it"


def find_tests_outside_every_lane(cwd: Path) -> tuple[tuple[str, str], ...]:
    lanes = LaneCheck(cwd)
    found: list[tuple[str, str]] = []
    for path in _discover_all_test_files(cwd):
        source_bytes = (cwd / path).read_bytes()
        if not any(marker in source_bytes for marker in _BUDGETED_LANE_EXCLUDED_MARKER_BYTES):
            continue
        source = source_bytes.decode("utf-8")
        if not _module_is_excluded_from_budgeted_lane(source, filename=path):
            continue
        tree = ast.parse(source, filename=path)
        module_markers = _module_level_marker_names(tree) or frozenset()
        for markers in _collect_test_marker_sets(tree, module_markers) or [module_markers]:
            reason = lanes.reason_no_lane_runs(markers, path)
            if reason is not None:
                found.append((path, reason))
                break
    return tuple(found)


def _discover_all_test_files(cwd: Path) -> tuple[str, ...]:
    tests_root = cwd / "tests"
    selected_files = {
        path.relative_to(cwd).as_posix()
        for pattern in ("test_*.py", "*_test.py")
        for path in tests_root.rglob(pattern)
        if path.is_file()
    }
    if not selected_files:
        raise RuntimeError(f"static pytest discovery selected no files under {tests_root}")
    return tuple(sorted(selected_files))


def _discover_profile_test_files(cwd: Path, *, integration_only: bool) -> tuple[str, ...]:
    integration_prefix = "tests/integration/"
    selected = tuple(
        path
        for path in _discover_all_test_files(cwd)
        if path.startswith(integration_prefix) is integration_only
    )
    if not selected:
        profile_name = _INTEGRATION_PROFILE if integration_only else _UNIT_PROFILE
        raise RuntimeError(f"static {profile_name} pytest discovery selected no files")
    return selected


def discover_unit_test_files(cwd: Path) -> tuple[str, ...]:
    return _discover_profile_test_files(cwd, integration_only=False)


def discover_integration_test_files(cwd: Path) -> tuple[str, ...]:
    return _discover_profile_test_files(cwd, integration_only=True)


def discover_fast_test_files(cwd: Path) -> tuple[str, ...]:
    missing_files = tuple(path for path in FAST_PROFILE_TEST_FILES if not (cwd / path).is_file())
    if missing_files:
        raise RuntimeError(f"static fast pytest discovery missing files: {missing_files}")
    return FAST_PROFILE_TEST_FILES


_DISCOVERY_WORKER_CAP: Final = 8
_PARALLEL_DISCOVERY_THRESHOLD: Final = 32
_DISCOVERY_CHUNK_SIZE: Final = 64
_DISCOVERY_FORK_CONTEXT = multiprocessing.get_context("fork")


def _inspect_test_file(
    payload: tuple[str, str, bool],
) -> tuple[str, str, int, bool]:
    cwd_str, path, is_required = payload
    cwd = Path(cwd_str)
    if is_required:
        source = (cwd / path).read_text(encoding="utf-8")
        weight = estimate_test_file_weight(source)
        return path, source, weight, True
    source_bytes = (cwd / path).read_bytes()
    source = source_bytes.decode("utf-8")
    if any(marker in source_bytes for marker in _BUDGETED_LANE_EXCLUDED_MARKER_BYTES) and (
        _module_is_excluded_from_budgeted_lane(source, filename=path)
    ):
        return path, source, 0, False
    if b"pytestmark" not in source_bytes or b"subprocess_e2e" not in source_bytes:
        weight = _DYNAMIC_TEST_FILE_WEIGHT_OVERRIDES.get(path) or _fast_test_count(source)
        return path, source, weight, True
    weight = _DYNAMIC_TEST_FILE_WEIGHT_OVERRIDES.get(path) or estimate_test_file_weight(source)
    return path, source, weight, True


def discover_test_files(cwd: Path) -> tuple[str, ...]:
    all_files = _discover_all_test_files(cwd)
    req_set = set(REQUIRED_AUTO_INTEGRATE_E2E_FILES)
    cwd_str = str(cwd)
    payloads = [(cwd_str, path, path in req_set) for path in all_files]
    workers = min(_DISCOVERY_WORKER_CAP, len(payloads), os.cpu_count() or 1)
    if workers <= 1 or len(payloads) < _PARALLEL_DISCOVERY_THRESHOLD:
        results = [_inspect_test_file(p) for p in payloads]
    else:
        with parent_bound_pool(workers, mp_context=_DISCOVERY_FORK_CONTEXT) as pool:
            results = list(pool.map(_inspect_test_file, payloads, chunksize=_DISCOVERY_CHUNK_SIZE))

    discovered: list[str] = []
    for path, source, weight, include in results:
        if include:
            _cache_source(path, source)
            _FILE_WEIGHT_CACHE[path] = weight
            discovered.append(path)
    selected = tuple(discovered)
    validate_required_auto_integrate_selection(selected)
    return selected


def discover_subprocess_e2e_files(cwd: Path) -> tuple[str, ...]:
    selected: list[str] = []
    for relative_path in _discover_all_test_files(cwd):
        source_bytes = (cwd / relative_path).read_bytes()
        if b"subprocess_e2e" not in source_bytes:
            continue
        source = source_bytes.decode("utf-8", errors="replace")
        try:
            tree = ast.parse(source, filename=relative_path)
        except SyntaxError:
            continue
        if _contains_subprocess_e2e(tree):
            selected.append(relative_path)
    if not selected:
        raise RuntimeError("static subprocess-E2E discovery selected no files")
    return tuple(selected)


def _contains_subprocess_e2e(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "subprocess_e2e"
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "mark"
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "pytest"
        ):
            return True
    return False


def _literal_parametrize_case_count(decorator: ast.expr) -> int:
    if not isinstance(decorator, ast.Call):
        return 1
    target = decorator.func
    if not (
        isinstance(target, ast.Attribute)
        and target.attr == "parametrize"
        and isinstance(target.value, ast.Attribute)
        and target.value.attr == "mark"
        and isinstance(target.value.value, ast.Name)
        and target.value.value.id == "pytest"
    ):
        return 1
    cases: ast.expr | None
    if len(decorator.args) > _PARAMETRIZE_CASES_ARGUMENT_INDEX:
        cases = decorator.args[_PARAMETRIZE_CASES_ARGUMENT_INDEX]
    else:
        cases = next(
            (keyword.value for keyword in decorator.keywords if keyword.arg == "argvalues"),
            None,
        )
    if isinstance(cases, ast.List):
        return max(1, len(cases.elts))
    if isinstance(cases, ast.Tuple):
        return max(1, len(cases.elts))
    if isinstance(cases, ast.Set):
        return max(1, len(cases.elts))
    return 1


def estimate_test_file_weight(source: str) -> int:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return 1
    weight = 0
    body_stack: list[list[ast.stmt]] = [list(tree.body)]
    while body_stack:
        body = body_stack[-1]
        if not body:
            body_stack.pop()
            continue
        node = body.pop()
        if isinstance(node, ast.ClassDef):
            body_stack.append(list(node.body))
            continue
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if not node.name.startswith("test_"):
            continue
        multiplier = 1
        for decorator in node.decorator_list:
            multiplier *= _literal_parametrize_case_count(decorator)
        weight += multiplier
    return max(1, weight)


_TEST_DEF_PATTERN = re.compile(r"^(?:\s*)(?:async )?def test_")


def _fast_test_count(source: str) -> int:
    if "parametrize" in source:
        return estimate_test_file_weight(source)
    return sum(1 for line in source.splitlines() if _TEST_DEF_PATTERN.match(line))


def _weight_from_test_count(test_count: int) -> int:
    return max(1, round(test_count * _BASE_SECONDS_PER_TEST / _WEIGHT_SECONDS_PER_UNIT))


def _test_file_weight(cwd: Path, relative_path: str) -> int:
    override = _DYNAMIC_TEST_FILE_WEIGHT_OVERRIDES.get(relative_path)
    if override is not None:
        return override
    test_count = _estimate_weight_from_cache(relative_path)
    if test_count is None:
        source = (cwd / relative_path).read_text(encoding="utf-8")
        test_count = estimate_test_file_weight(source)
    weight = _weight_from_test_count(test_count)
    if relative_path in REQUIRED_AUTO_INTEGRATE_E2E_FILES:
        return weight * _REQUIRED_E2E_WEIGHT_MULTIPLIER
    return weight


_FILE_SOURCE_CACHE: dict[str, str] = {}
_FILE_WEIGHT_CACHE: dict[str, int] = {}


def _cache_source(path: str, source: str) -> None:
    _FILE_SOURCE_CACHE[path] = source


def _estimate_weight_from_cache(path: str) -> int | None:
    cached_source = _FILE_SOURCE_CACHE.get(path)
    if cached_source is None:
        return None
    cached_weight = _FILE_WEIGHT_CACHE.get(path)
    if cached_weight is not None:
        return cached_weight
    weight = estimate_test_file_weight(cached_source)
    _FILE_WEIGHT_CACHE[path] = weight
    return weight


def reset_discovery_cache() -> None:
    _FILE_SOURCE_CACHE.clear()
    _FILE_WEIGHT_CACHE.clear()


def _remaining_seconds(deadline: float, monotonic: Callable[[], float]) -> float:
    return max(0.0, deadline - monotonic())


def _decode_output(output: bytes | None) -> str:
    return output.decode("utf-8", errors="replace") if output else ""


def _reap_process(
    process: ShardProcess,
    *,
    timeout_seconds: float,
) -> tuple[str, str]:
    try:
        stdout, stderr = process.communicate(timeout=max(0.0, timeout_seconds))
    except subprocess.TimeoutExpired:
        process.cleanup_orphans()
        if timeout_seconds <= 0.0:
            return "", ""
        return "", "pytest shard did not exit after termination\n"
    process.cleanup_orphans()
    return _decode_output(stdout), _decode_output(stderr)


def _drain_running_process(
    process: ShardProcess,
    *,
    timeout_seconds: float,
) -> tuple[int, tuple[str, str]] | None:
    try:
        stdout, stderr = process.communicate(timeout=max(0.0, timeout_seconds))
    except subprocess.TimeoutExpired:
        return None
    returncode = process.poll()
    if returncode is None:
        return None
    process.cleanup_orphans()
    return returncode, (_decode_output(stdout), _decode_output(stderr))


def _terminate_and_reap(
    processes: Sequence[ShardProcess],
    *,
    deadline: float,
    monotonic: Callable[[], float],
    started: RunProcesses,
) -> tuple[tuple[str, str], ...]:
    started.end()
    for process in processes:
        if process.poll() is None:
            try:
                if isinstance(process, ManagedProcess):
                    _PYTEST_SHARD_PROCESS_MANAGER.terminate(
                        process,
                        grace_period_s=0.0,
                        issuer=ProcessTerminationIssuer.TEST_RUNNER,
                    )
                else:
                    terminate_unmanaged(
                        process,
                        grace_period_s=0.0,
                        issuer=ProcessTerminationIssuer.TEST_RUNNER,
                    )
            except (OSError, RuntimeError, ValueError) as exc:
                print(
                    f"warning: shard terminate raised {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
    outputs = []
    for process in processes:
        remaining = min(
            _SHARD_TERMINATION_DRAIN_SECONDS,
            _remaining_seconds(deadline, monotonic),
        )
        outputs.append(_reap_process(process, timeout_seconds=remaining))
    return tuple(outputs)


def _print_shard_outputs(outputs: Sequence[tuple[str, str]]) -> None:
    for stdout, stderr in outputs:
        if stdout:
            print(stdout, end="" if stdout.endswith("\n") else "\n")
        if stderr:
            print(stderr, end="" if stderr.endswith("\n") else "\n", file=sys.stderr)


def _print_timeout_diagnostics(
    shards: Sequence[Sequence[str]],
    processes: Sequence[ShardProcess],
    *,
    started_at: float,
    monotonic: Callable[[], float],
    first_index: int = 0,
) -> None:
    elapsed_seconds = monotonic() - started_at
    for index, (shard, process) in enumerate(zip(shards[: len(processes)], processes, strict=True)):
        if process.poll() is None:
            print(
                f"pytest shard {first_index + index} timed out after {elapsed_seconds:.2f}s; "
                f"files: {', '.join(shard)}",
                file=sys.stderr,
            )


def _finalize_shard_returncode(
    processes: Sequence[ShardProcess],
    *,
    empty_selection_returncode: int | None,
) -> int:
    if empty_selection_returncode is None:
        return 0
    returncodes = tuple(process.poll() for process in processes)
    if returncodes and all(returncode == empty_selection_returncode for returncode in returncodes):
        return empty_selection_returncode
    return 0


_TIME_LIMIT_REASON: Final = "the suite time limit was reached"


@dataclasses.dataclass
class _LaneResults:
    report_every_shard: bool
    shards: list[tuple[Sequence[str], Path]] = dataclasses.field(default_factory=list)
    returncodes: dict[int, int] = dataclasses.field(default_factory=dict)
    stopped: dict[int, str] = dataclasses.field(default_factory=dict)
    stop_reasons: list[str] = dataclasses.field(default_factory=list)
    reports_before_the_stop: dict[int, tuple[str, ...]] = dataclasses.field(default_factory=dict)

    def add_shards(self, shards: Sequence[Sequence[str]], basetemp_root: Path) -> int:
        first_index = len(self.shards)
        self.shards.extend(
            (shard, basetemp_root / f"shard-{index}.report")
            for index, shard in enumerate(shards, start=first_index)
        )
        return first_index

    def report_path(self, index: int) -> Path | None:
        return self.shards[index][1] if self.report_every_shard else None

    def stop(self, first_index: int, processes: Sequence[ShardProcess], reason: str) -> None:
        self.stop_reasons.append(reason)
        for index, process in enumerate(processes, start=first_index):
            returncode = process.poll()
            if returncode is not None:
                self.returncodes[index] = returncode
        for index in range(first_index, len(self.shards)):
            if index not in self.returncodes:
                self.stopped[index] = reason
                with contextlib.suppress(OSError, UnicodeDecodeError):
                    self.reports_before_the_stop[index] = _read_shard_report(self.shards[index][1])

    def print_summary(self) -> int:
        failures: list[str] = []
        without_result: list[str] = []
        failed_shards = 0
        for index, (files, report_path) in enumerate(self.shards):
            lines = self.reports_before_the_stop.get(index)
            if lines is None:
                lines = _read_shard_report(report_path)
            failed_tests = [line for line in lines if line != SHARD_REPORT_FINISHED]
            failures.extend(f"failed in shard {index}: {test}" for test in failed_tests)
            returncode = self.returncodes.get(index)
            reason = self.stopped.get(index)
            if returncode == 0 and SHARD_REPORT_FINISHED not in lines:
                reason = "it exited with code 0 before pytest finished"
            if reason is not None:
                without_result.append(
                    f"no result from shard {index}: {reason}; files: {', '.join(files)}"
                )
            elif returncode != 0:
                failed_shards += 1
                if not failed_tests:
                    failures.append(
                        f"failed in shard {index}: exit code {returncode}, no failed test "
                        f"reported; files: {', '.join(files)}"
                    )
        first_failure = next((code for code in self.returncodes.values() if code != 0), 0)
        passed = len(self.shards) - failed_shards - len(without_result)
        sys.stdout.flush()
        print(
            f"{len(self.shards)} shards: {passed} passed, {failed_shards} failed, "
            f"{len(without_result)} without a result",
            *failures,
            *without_result,
            *(f"stopped early: {reason}" for reason in self.stop_reasons),
            sep="\n",
            file=sys.stderr,
        )
        return first_failure or int(bool(without_result))


def _read_shard_report(path: Path) -> tuple[str, ...]:
    if not path.exists():
        return ()
    return tuple(sorted(set(path.read_text(encoding="utf-8").splitlines())))


def _run_shards(
    shards: Sequence[Sequence[str]],
    *,
    cwd: Path,
    env: Mapping[str, str],
    basetemp_root: Path,
    deadline: float,
    started_at: float,
    spawner: ShardSpawner,
    monotonic: Callable[[], float],
    wait: Callable[[float], None],
    marker_expression: str = _VERIFICATION_MARK_EXPRESSION,
    xdist_workers: str = "0",
    successful_returncodes: frozenset[int] = frozenset((0,)),
    empty_selection_returncode: int | None = None,
    lane: _LaneResults,
    started: RunProcesses,
) -> int:
    processes: list[ShardProcess] = []
    first_index = lane.add_shards(shards, basetemp_root)
    try:
        for shard_index, shard in enumerate(shards, start=first_index):
            if _remaining_seconds(deadline, monotonic) <= 0:
                _print_timeout_diagnostics(
                    shards,
                    processes,
                    started_at=started_at,
                    monotonic=monotonic,
                    first_index=first_index,
                )
                lane.stop(first_index, processes, _TIME_LIMIT_REASON)
                outputs = _terminate_and_reap(
                    processes,
                    deadline=deadline,
                    monotonic=monotonic,
                    started=started,
                )
                _print_shard_outputs(outputs)
                return TIMEOUT_EXIT_CODE
            manifest_path = basetemp_root / f"shard-{shard_index}.manifest"
            manifest_path.write_text(
                "".join(f"{path}\n" for path in shard),
                encoding="utf-8",
            )
            print(
                f"pytest shard {shard_index}: {len(shard)} files, "
                f"xdist={xdist_workers}, started at {monotonic() - started_at:.2f}s",
                flush=True,
            )
            shard_basetemp = basetemp_root / f"shard-{shard_index}"
            shard_basetemp.mkdir(mode=0o700, parents=True, exist_ok=True)
            shard_tmpdir = basetemp_root / f"shard-{shard_index}-tmp"
            shard_tmpdir.mkdir(mode=0o700, parents=True, exist_ok=True)
            processes.append(
                spawner(
                    _shard_command(
                        manifest_path=manifest_path,
                        basetemp=shard_basetemp,
                        marker_expression=marker_expression,
                        xdist_workers=xdist_workers,
                        report_path=lane.report_path(shard_index),
                    ),
                    cwd=cwd,
                    env={**env, "TMPDIR": str(shard_tmpdir)},
                )
            )
    except OSError as exc:
        lane.stop(first_index, processes, f"a shard could not start: {exc}")
        outputs = _terminate_and_reap(
            processes, deadline=deadline, monotonic=monotonic, started=started
        )
        _print_shard_outputs(outputs)
        print(f"failed to start pytest shard: {exc}", file=sys.stderr)
        return 2

    completed: dict[int, tuple[str, str]] = {}
    while len(completed) < len(processes):
        if _remaining_seconds(deadline, monotonic) <= 0:
            _print_timeout_diagnostics(
                shards,
                processes,
                started_at=started_at,
                monotonic=monotonic,
                first_index=first_index,
            )
            lane.stop(first_index, processes, _TIME_LIMIT_REASON)
            outputs = _terminate_and_reap(
                processes,
                deadline=deadline,
                monotonic=monotonic,
                started=started,
            )
            _print_shard_outputs(outputs)
            return TIMEOUT_EXIT_CODE
        for index, process in enumerate(processes):
            if index in completed:
                continue
            returncode = process.poll()
            if returncode is None:
                drained = _drain_running_process(
                    process,
                    timeout_seconds=min(
                        _SHARD_POLL_INTERVAL_SECONDS,
                        _remaining_seconds(deadline, monotonic),
                    ),
                )
                if drained is None:
                    continue
                returncode, completed[index] = drained
            else:
                completed[index] = _reap_process(
                    process,
                    timeout_seconds=_remaining_seconds(deadline, monotonic),
                )
            print(
                f"pytest shard {first_index + index}: exit={returncode}, "
                f"elapsed={monotonic() - started_at:.2f}s",
                flush=True,
            )
            lane.returncodes[first_index + index] = returncode
            if not lane.report_every_shard and returncode not in successful_returncodes:
                siblings = [
                    sibling
                    for sibling_index, sibling in enumerate(processes)
                    if sibling_index not in completed
                ]
                sibling_outputs = _terminate_and_reap(
                    siblings,
                    deadline=deadline,
                    monotonic=monotonic,
                    started=started,
                )
                all_outputs = [
                    completed.get(output_index, ("", "")) for output_index in range(len(processes))
                ]
                for sibling_index, output in zip(
                    (
                        candidate
                        for candidate in range(len(processes))
                        if candidate not in completed
                    ),
                    sibling_outputs,
                    strict=True,
                ):
                    all_outputs[sibling_index] = output
                _print_shard_outputs(all_outputs)
                return returncode
        if len(completed) < len(processes):
            wait(min(_SHARD_POLL_INTERVAL_SECONDS, _remaining_seconds(deadline, monotonic)))

    _print_shard_outputs([completed[index] for index in range(len(processes))])
    return _finalize_shard_returncode(
        processes,
        empty_selection_returncode=empty_selection_returncode,
    )


def _select_test_files(
    *,
    cwd: Path,
    file_discoverer: Callable[[Path], tuple[str, ...]],
    profile: str | None,
    auto_integrate_e2e_only: bool,
    subprocess_e2e_only: bool,
) -> tuple[tuple[str, ...], str, tuple[str, ...], int | None]:
    if profile is not None and profile not in _FOCUSED_PROFILES:
        raise ValueError(f"unknown test-suite profile: {profile}")
    active_selector_count = sum((auto_integrate_e2e_only, subprocess_e2e_only, profile is not None))
    if active_selector_count > 1:
        raise ValueError("test-suite profiles are mutually exclusive")
    if profile == _UNIT_PROFILE:
        return (
            discover_unit_test_files(cwd),
            _FOCUSED_PROFILE_MARK_EXPRESSION,
            (),
            None,
        )
    if profile == _INTEGRATION_PROFILE:
        return (
            discover_integration_test_files(cwd),
            _FOCUSED_PROFILE_MARK_EXPRESSION,
            (),
            None,
        )
    if profile == _FAST_PROFILE:
        return (
            discover_fast_test_files(cwd),
            _FOCUSED_PROFILE_MARK_EXPRESSION,
            (),
            None,
        )
    if auto_integrate_e2e_only:
        return (
            tuple(
                path
                for path in REQUIRED_AUTO_INTEGRATE_E2E_FILES
                if path not in NON_SELECTABLE_REQUIRED_REGISTRY_FILES
            ),
            _VERIFICATION_MARK_EXPRESSION,
            (),
            None,
        )
    if subprocess_e2e_only:
        selected_files = discover_subprocess_e2e_files(cwd)
        validate_exclusive_subprocess_e2e_selection(selected_files)
        exclusive_files = tuple(
            path for path in selected_files if path in set(EXCLUSIVE_SUBPROCESS_E2E_FILES)
        )
        general_files = tuple(
            path for path in selected_files if path not in set(EXCLUSIVE_SUBPROCESS_E2E_FILES)
        )
        return (
            general_files,
            _SUBPROCESS_E2E_MARK_EXPRESSION,
            exclusive_files,
            0,
        )
    discovered_files = file_discoverer(cwd)
    validate_required_auto_integrate_selection(discovered_files)
    required_files = tuple(
        path for path in discovered_files if path in set(REQUIRED_AUTO_INTEGRATE_E2E_FILES)
    )
    selected_files = tuple(
        path for path in discovered_files if path not in set(REQUIRED_AUTO_INTEGRATE_E2E_FILES)
    )
    required_shard_count = _required_e2e_shard_count() if required_files else None
    return (selected_files, _VERIFICATION_MARK_EXPRESSION, required_files, required_shard_count)


def run_test_suites(
    *,
    cwd: Path,
    suite_timeout_seconds: float = DEFAULT_SUITE_TIMEOUT_SECONDS,
    spawner: ShardSpawner = _default_spawner,
    file_discoverer: Callable[[Path], tuple[str, ...]] = discover_test_files,
    file_weigher: Callable[[Path, str], int] = _test_file_weight,
    monotonic: Callable[[], float] = time.monotonic,
    wait: Callable[[float], None] = time.sleep,
    auto_integrate_e2e_only: bool = False,
    subprocess_e2e_only: bool = False,
    profile: str | None = None,
) -> int:
    started_at = monotonic()
    deadline = started_at + suite_timeout_seconds
    inherited_env = dict(os.environ)
    inherited_env.pop("PYTEST_DISABLE_PLUGIN_AUTOLOAD", None)
    pythonpath = inherited_env.get("PYTHONPATH")
    if pythonpath is None or Path(pythonpath).resolve() != cwd.resolve():
        inherited_env.pop("PYTHONPATH", None)
    env = build_timeout_env(
        base_env=inherited_env,
        test_timeout_seconds=timeout_seconds_from_env(
            TEST_TIMEOUT_ENV, DEFAULT_TEST_TIMEOUT_SECONDS
        ),
        suite_timeout_seconds=suite_timeout_seconds,
    )
    (
        selected_files,
        marker_expression,
        required_e2e_shard,
        required_e2e_shard_count,
    ) = _select_test_files(
        cwd=cwd,
        file_discoverer=file_discoverer,
        profile=profile,
        auto_integrate_e2e_only=auto_integrate_e2e_only,
        subprocess_e2e_only=subprocess_e2e_only,
    )

    shards = partition_selected_files(
        selected_files,
        worker_count=int(_pytest_workers()),
        file_weights={path: file_weigher(cwd, path) for path in selected_files},
    )
    required_e2e_shards: tuple[tuple[str, ...], ...] = ()
    if required_e2e_shard:
        if required_e2e_shard_count and required_e2e_shard_count > 1:
            required_e2e_shards = partition_selected_files(
                required_e2e_shard,
                worker_count=required_e2e_shard_count,
                file_weights={path: file_weigher(cwd, path) for path in required_e2e_shard},
            )
        else:
            required_e2e_shards = (required_e2e_shard,)

    if required_e2e_shards:
        validate_exact_file_assignment(
            (*selected_files, *(path for shard in required_e2e_shards for path in shard)),
            (*shards, *required_e2e_shards),
        )
    else:
        validate_exact_file_assignment(selected_files, shards)
    print(
        f"pytest preparation: {len(selected_files) + len(required_e2e_shard)} files, "
        f"{len(shards) + len(required_e2e_shards)} shards in {monotonic() - started_at:.2f}s",
        flush=True,
    )
    temp_directory_prefix: str
    if profile is not None:
        temp_directory_prefix = profile
    elif auto_integrate_e2e_only:
        temp_directory_prefix = "auto-integrate-e2e"
    elif subprocess_e2e_only:
        temp_directory_prefix = "subprocess-e2e"
    else:
        temp_directory_prefix = "verification"
    with (
        owned_shard_root(f"{temp_directory_prefix}-") as basetemp_path,
        run_processes() as started,
    ):
        env.update(started.env)
        successful_returncodes = frozenset((0, 5)) if profile is not None else frozenset((0,))
        empty_selection_returncode = 5 if profile is not None else None
        run_required_concurrently = bool(required_e2e_shards and not subprocess_e2e_only)
        all_shards = (*shards, *required_e2e_shards) if run_required_concurrently else shards
        lane = _LaneResults(report_every_shard=subprocess_e2e_only)
        general_result = _run_shards(
            all_shards,
            cwd=cwd,
            env=env,
            basetemp_root=basetemp_path,
            deadline=deadline,
            started_at=started_at,
            spawner=spawner,
            monotonic=monotonic,
            wait=wait,
            marker_expression=marker_expression,
            xdist_workers=_xdist_workers_per_shard(),
            successful_returncodes=successful_returncodes,
            empty_selection_returncode=empty_selection_returncode,
            lane=lane,
            started=started,
        )
        if not lane.report_every_shard and general_result not in successful_returncodes:
            return general_result
        if not lane.report_every_shard:
            return general_result
        exclusive_result = 0
        if required_e2e_shards:
            exclusive_result = _run_shards(
                (required_e2e_shards[0],),
                cwd=cwd,
                env=env,
                basetemp_root=basetemp_path,
                deadline=deadline,
                started_at=started_at,
                spawner=spawner,
                monotonic=monotonic,
                wait=wait,
                marker_expression=marker_expression,
                xdist_workers=_EXCLUSIVE_SUBPROCESS_E2E_SHARD_XDIST_WORKERS,
                successful_returncodes=successful_returncodes,
                empty_selection_returncode=empty_selection_returncode,
                lane=lane,
                started=started,
            )
        summary_result = lane.print_summary()
        return general_result or exclusive_result or summary_result


def _run_durations_profile(cwd: Path) -> int:
    inherited_env = dict(os.environ)
    inherited_env.pop("PYTEST_DISABLE_PLUGIN_AUTOLOAD", None)
    pythonpath = inherited_env.get("PYTHONPATH")
    if pythonpath is None or Path(pythonpath).resolve() != cwd.resolve():
        inherited_env.pop("PYTHONPATH", None)
    env = build_timeout_env(
        base_env=inherited_env,
        test_timeout_seconds=timeout_seconds_from_env(
            TEST_TIMEOUT_ENV, DEFAULT_TEST_TIMEOUT_SECONDS
        ),
        suite_timeout_seconds=DEFAULT_SUITE_TIMEOUT_SECONDS,
    )
    seen_files: dict[str, None] = {}
    for test_file in (*discover_test_files(cwd), *REQUIRED_AUTO_INTEGRATE_E2E_FILES):
        seen_files[test_file] = None
    files = tuple(seen_files)
    basetemp_parent = Path(tempfile.gettempdir()) / "ralph-pytest-durations"
    basetemp_parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="durations-", dir=basetemp_parent) as tmp_root:
        for index, relative_path in enumerate(files):
            command = (
                sys.executable,
                "-m",
                "pytest",
                relative_path,
                "-q",
                "--no-header",
                "-p",
                "no:cacheprovider",
                "--durations=0",
                "--durations-min=0.0001",
                "--basetemp",
                str(Path(tmp_root) / str(index)),
            )
            file_started_at = time.monotonic()
            with run_processes() as started:
                process = _default_spawner(command, cwd=cwd, env={**env, **started.env})
                _reap_process(process, timeout_seconds=_DURATIONS_PER_FILE_TIMEOUT_SECONDS)
            print(f"{relative_path}: {time.monotonic() - file_started_at}", flush=True)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    sanitize_process_environment()
    arguments = tuple(argv or ())
    deadline = contended_step_timeout(DEFAULT_SUITE_TIMEOUT_SECONDS, host_load_share())
    if arguments == ("--auto-integrate-e2e",):
        return run_test_suites(
            cwd=Path.cwd(), suite_timeout_seconds=deadline, auto_integrate_e2e_only=True
        )
    if arguments == ("--subprocess-e2e",):
        return run_test_suites(
            cwd=Path.cwd(), suite_timeout_seconds=deadline, subprocess_e2e_only=True
        )
    if arguments == ("--profile", _DURATIONS_PROFILE):
        return _run_durations_profile(cwd=Path.cwd())
    if (
        len(arguments) == _PROFILE_OPTION_ARGUMENT_COUNT
        and arguments[0] == "--profile"
        and arguments[1] in _FOCUSED_PROFILES
    ):
        return run_test_suites(cwd=Path.cwd(), suite_timeout_seconds=deadline, profile=arguments[1])
    if arguments:
        raise SystemExit(
            "ralph.test_suites accepts --profile unit, --profile integration, --profile fast, or --profile durations, "
            "--auto-integrate-e2e, or --subprocess-e2e"
        )
    return run_test_suites(cwd=Path.cwd(), suite_timeout_seconds=deadline)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
