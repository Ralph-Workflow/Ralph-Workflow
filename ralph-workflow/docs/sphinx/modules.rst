Python API Reference
====================

This section documents every public Ralph Workflow subpackage. All modules listed below are part of the maintained Python package under `ralph-workflow/ralph/`.

----

Pipeline Integration Resolution
-------------------------------

The integration-resolution invariant is the authoritative fail-closed
pre-dispatch guard. It prevents ordinary pipeline phases from observing a
worktree that has an in-progress rebase, an in-progress merge, or unmerged
porcelain entries. Ordinary uncommitted work is NOT such evidence: a
development phase writes files and only commits at the commit seam, so
treating any dirty worktree as unresolved integration would block every
run.

ralph.pipeline.accepted_conflict_deletions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.accepted_conflict_deletions
   :members:
   :show-inheritance:

ralph.pipeline.resolved_conflicts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.resolved_conflicts
   :members:
   :show-inheritance:

ralph.pipeline.capture_progress
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.capture_progress
   :members:
   :show-inheritance:

ralph.pipeline.catchup_local_copies
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.catchup_local_copies
   :members:
   :show-inheritance:

ralph.pipeline.gate_slot_runner
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_slot_runner
   :members:
   :show-inheritance:

ralph.pipeline.landed_rebase_reconciler
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.landed_rebase_reconciler
   :members:
   :show-inheritance:

ralph.pipeline.integration_resolution
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_resolution
   :members:

ralph.pipeline.integration_dispatch_blocked_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_dispatch_blocked_error
   :members:

ralph.mcp.runtime_executors
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.runtime_executors
   :members:

----

Top-Level
---------

The top-level package exposes version metadata, the CLI entrypoint
(`ralph.main`), platform detection helpers, and the runtime verification
primitives used by ``make verify``. See
:doc:`developer-internals` for the contributor map and
:doc:`configuration` for how layered config and policy defaults are wired
together.

ralph
~~~~~

.. automodule:: ralph
   :no-members:

ralph.main
~~~~~~~~~~

.. automodule:: ralph.main
   :members:
   :show-inheritance:

ralph.pipeline.integration_attempt_ledger
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_attempt_ledger
   :members:
   :show-inheritance:

ralph.pipeline.integration_decision
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_decision
   :members:
   :show-inheritance:

ralph.pipeline.integration_director
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_director
   :members:
   :show-inheritance:

ralph.pipeline.integration_observation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_observation
   :members:
   :show-inheritance:

ralph.pipeline.integration_owner
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_owner
   :members:
   :show-inheritance:

ralph.pipeline.integration_actions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_actions
   :members:
   :show-inheritance:

ralph.pipeline.integration_cleanup
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_cleanup
   :members:
   :show-inheritance:

ralph.pipeline.integration_ladder
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_ladder
   :members:
   :show-inheritance:

ralph.pipeline.integration_preservation_bundle
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_preservation_bundle
   :members:
   :show-inheritance:

ralph.logging
~~~~~~~~~~~~~

.. automodule:: ralph.logging
   :members:
   :show-inheritance:

ralph.onboarding
~~~~~~~~~~~~~~~~

.. automodule:: ralph.onboarding
   :members:
   :show-inheritance:

ralph.install_generation_pruner
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.install_generation_pruner
   :members:
   :show-inheritance:

ralph.install
~~~~~~~~~~~~~

.. automodule:: ralph.install
   :members:
   :show-inheritance:

ralph.install_timeouts
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.install_timeouts
   :members:
   :show-inheritance:

ralph.platform
~~~~~~~~~~~~~~

.. automodule:: ralph.platform
   :no-members:

ralph.platform.detection
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.platform.detection
   :members:
   :show-inheritance:

ralph.platform.models
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.platform.models
   :members:
   :show-inheritance:

ralph.platform.architecture
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.platform.architecture
   :members:
   :show-inheritance:

ralph.platform.environment_info
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.platform.environment_info
   :members:
   :show-inheritance:

ralph.platform.operating_system
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.platform.operating_system
   :members:
   :show-inheritance:

ralph.contrib
~~~~~~~~~~~~~

.. automodule:: ralph.contrib
   :no-members:

ralph.contrib.cla
~~~~~~~~~~~~~~~~~

.. automodule:: ralph.contrib.cla
   :members:
   :show-inheritance:

ralph.update_check
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.update_check
   :members:
   :show-inheritance:

ralph.update_check.compare
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.update_check.compare
   :members:
   :show-inheritance:

ralph.update_check.environment
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.update_check.environment
   :members:
   :show-inheritance:

ralph.update_check.gating
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.update_check.gating
   :members:
   :show-inheritance:

ralph.update_check.pypi
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.update_check.pypi
   :members:
   :show-inheritance:

ralph.update_check.state
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.update_check.state
   :members:
   :show-inheritance:

ralph.verify
~~~~~~~~~~~~

.. automodule:: ralph.verify
   :members:
   :show-inheritance:

ralph.verify_steps
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.verify_steps
   :members:
   :show-inheritance:

ralph.verify_budget
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.verify_budget
   :members:
   :show-inheritance:

ralph.runtime_events
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.runtime_events
   :members:
   :show-inheritance:

ralph.timeout_defaults
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.timeout_defaults
   :members:
   :show-inheritance:

ralph.text_size
~~~~~~~~~~~~~~~

.. automodule:: ralph.text_size
   :members:
   :show-inheritance:

ralph.verify_timeout
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.verify_timeout
   :no-members:

ralph.__main__
~~~~~~~~~~~~~~

.. Note: ralph.__main__ is the ``python -m ralph`` entry point; using :no-members:
   since it contains no public API beyond invoking the CLI.

.. automodule:: ralph.__main__
   :no-members:

ralph.instance_status
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.instance_status
   :members:
   :show-inheritance:

ralph.program_name
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.program_name
   :members:
   :show-inheritance:

ralph.project_urls
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_urls
   :members:
   :show-inheritance:

ralph.checked_accessors
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.checked_accessors
   :members:
   :show-inheritance:

ralph.failure_digest
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.failure_digest
   :members:
   :show-inheritance:

ralph.pydantic_validation_errors
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pydantic_validation_errors
   :members:
   :show-inheritance:

ralph.logging_models
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.logging_models
   :members:
   :show-inheritance:

ralph.logging_worker_sink
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.logging_worker_sink
   :members:
   :show-inheritance:

ralph.session_runtime
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.session_runtime
   :members:
   :show-inheritance:

ralph.rich_protocols
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.rich_protocols
   :members:
   :show-inheritance:

ralph.pydantic_compat
~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.pydantic_compat defines ``RalphBaseModel`` as a TYPE_CHECKING
   static facade that re-exports ``pydantic.BaseModel`` at runtime; using
   :no-members: avoids duplicate object-description warnings from autodoc on
   the conditional class definitions.

.. automodule:: ralph.pydantic_compat
   :no-members:

ralph.pytest_shard_roots
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pytest_shard_roots
   :members:
   :show-inheritance:

ralph.test_suites
~~~~~~~~~~~~~~~~~

.. Note: ralph.test_suites contains a ``SuiteRunner`` Protocol guarded by
   ``TYPE_CHECKING`` and helper code that is only meaningful from a
   subprocess driver; using :no-members: keeps autodoc from introspecting the
   conditional protocol. The CLI entry is registered separately under
   ``ralph.cli.commands`` where it is documented in full.

.. automodule:: ralph.test_suites
   :no-members:

ralph.test_suite_registry
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.test_suite_registry
   :members:

----

CLI
---

The CLI is a Typer application built on :doc:`cli`. It exposes every
subcommand a user runs day to day: ``init``, ``diagnose``, ``run``,
``commit``, ``cleanup``, ``explain``, ``smoke``, and
``star`` — plus policy helpers (``check-policy``, ``contribute``).
Each command lives in its own submodule so the CLI surface stays
discoverable and individual commands can be tested in isolation.

ralph.cli
~~~~~~~~~

.. automodule:: ralph.cli
   :members:
   :show-inheritance:

ralph.cli.main
~~~~~~~~~~~~~~

.. automodule:: ralph.cli.main
   :members:
   :show-inheritance:

ralph.cli.commands
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands
   :members:
   :show-inheritance:

ralph.cli.commands.cleanup
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.cleanup
   :members:
   :show-inheritance:

ralph.cli.commands.commit
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.commit
   :members:
   :show-inheritance:

ralph.cli.commands.contribute
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.contribute
   :members:
   :show-inheritance:

ralph.cli.commands.diagnose
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.diagnose
   :members:
   :show-inheritance:

ralph.cli.commands.init
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.init
   :members:
   :show-inheritance:

ralph.cli.commands.run
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.run
   :members:
   :show-inheritance:

ralph.cli.commands.smoke
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.smoke
   :members:
   :show-inheritance:

ralph.cli.commands.smoke_agent_defaults
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.smoke_agent_defaults
   :members:
   :show-inheritance:

ralph.cli.commands.smoke_binary_override
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.smoke_binary_override
   :members:
   :show-inheritance:

ralph.cli.commands.star
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.star
   :members:
   :show-inheritance:

ralph.cli.commands.check_policy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.check_policy
   :members:
   :show-inheritance:

ralph.cli.commands.explain
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.explain
   :members:
   :show-inheritance:

ralph.cli.commands.workspace_health
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.workspace_health
   :members:
   :show-inheritance:

Config
------

This group holds the Pydantic models, loaders, and bootstrap helpers
that back Ralph Workflow's layered config (CLI flag → project-local
→ user-global → bundled defaults). The merged ``UnifiedConfig`` is what
the runtime sees on every run. See :doc:`configuration` for the
operator-facing reference (which now folds in the policy-driven
overhaul migration background).

ralph.config
~~~~~~~~~~~~

.. Note: ralph.config re-exports from its submodules; using :no-members: avoids
   duplicate cross-reference warnings.

.. automodule:: ralph.config
   :no-members:

ralph.config.bootstrap
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.bootstrap
   :members:
   :show-inheritance:

ralph.config.agent_detection
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.agent_detection
   :members:
   :show-inheritance:

ralph.config.agents_bootstrap
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.agents_bootstrap
   :members:
   :show-inheritance:

ralph.config.agents_file_writer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.agents_file_writer
   :members:
   :show-inheritance:

ralph.config.config_error_messages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.config_error_messages
   :members:
   :show-inheritance:

ralph.config.enums
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.enums
   :members:
   :show-inheritance:

ralph.config.loader
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.loader
   :members:
   :show-inheritance:

ralph.config.mcp_loader
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.mcp_loader
   :members:
   :show-inheritance:

ralph.config.mcp_models
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.mcp_models
   :members:
   :show-inheritance:

ralph.config.models
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.models
   :members:
   :show-inheritance:

ralph.config.unreadable_config_finding
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.unreadable_config_finding
   :members:
   :show-inheritance:

ralph.config.welcome
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.welcome
   :members:
   :show-inheritance:

ralph.config.agent_config
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.agent_config
   :members:
   :show-inheritance:

ralph.config.agent_transport
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.agent_transport
   :members:
   :show-inheritance:

ralph.config.ccs_config
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.ccs_config
   :members:
   :show-inheritance:

ralph.config.general_config
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.general_config
   :members:
   :show-inheritance:

ralph.config.gitlink_policy_config
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.gitlink_policy_config
   :members:
   :show-inheritance:

ralph.config.gitlink_preference
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.gitlink_preference
   :members:
   :show-inheritance:

ralph.config.conflict_resolution_config
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.conflict_resolution_config
   :members:
   :show-inheritance:

ralph.config.json_parser_type
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.json_parser_type
   :members:
   :show-inheritance:

ralph.config.mcp_server_spec
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.mcp_server_spec
   :members:
   :show-inheritance:

ralph.config.pause_on_exit
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.pause_on_exit
   :members:
   :show-inheritance:

ralph.config.recovery_strategy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.recovery_strategy
   :members:
   :show-inheritance:

ralph.config.verbosity
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.verbosity
   :members:
   :show-inheritance:

ralph.config.web_search_config
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.web_search_config
   :members:
   :show-inheritance:

ralph.config.web_service_configs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.config.web_service_configs
   :members:
   :show-inheritance:

Policy
------

The policy group is the heart of Ralph Workflow's policy-driven
pipeline: it loads, validates, explains, and renders the TOML policy
tables (``pipeline.toml``, ``agents.toml``, ``artifacts.toml``,
``mcp.toml``). The runtime is a generic policy interpreter; behavior
changes land in ``ralph/policy/defaults/`` rather than in code. See
:doc:`concepts` for the model and
:doc:`configuration` for the explain surface used by ``ralph
explain``.

ralph.policy
~~~~~~~~~~~~

.. automodule:: ralph.policy
   :no-members:

ralph.policy.conflict_chain_warnings
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.conflict_chain_warnings
   :members:
   :show-inheritance:

ralph.policy.resolution_names
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.resolution_names
   :members:
   :show-inheritance:

ralph.policy.loader
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.loader
   :members:
   :show-inheritance:

ralph.policy.models
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.models
   :members:
   :show-inheritance:

ralph.policy.validation
~~~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.policy.validation re-exports from its submodules; using
   :no-members: avoids duplicate object-description warnings.

.. automodule:: ralph.policy.validation
   :no-members:

ralph.policy.explain
~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.policy.explain re-exports from its submodules; using :no-members:
   avoids duplicate cross-reference warnings.

.. automodule:: ralph.policy.explain
   :no-members:

ralph.policy.explain.budget_counter_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.budget_counter_explanation
   :members:
   :show-inheritance:

ralph.policy.explain.commit_policy_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.commit_policy_explanation
   :members:
   :show-inheritance:

ralph.policy.explain.cycle_timebox_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.cycle_timebox_explanation
   :members:
   :show-inheritance:

ralph.policy.explain.loop_counter_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.loop_counter_explanation
   :members:
   :show-inheritance:

ralph.policy.explain.lifecycle_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.lifecycle_explanation
   :members:
   :show-inheritance:

ralph.policy.explain.loop_policy_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.loop_policy_explanation
   :members:
   :show-inheritance:

ralph.policy.explain.parallel_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.parallel_explanation
   :members:
   :show-inheritance:

ralph.policy.explain.phase_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.phase_explanation
   :members:
   :show-inheritance:

ralph.policy.explain.policy_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.policy_explanation
   :members:
   :show-inheritance:

ralph.policy.explain.post_commit_route_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.post_commit_route_explanation
   :members:
   :show-inheritance:

ralph.policy.explain.recovery_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.recovery_explanation
   :members:
   :show-inheritance:

ralph.policy.explain.terminal_outcome_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.terminal_outcome_explanation
   :members:
   :show-inheritance:

ralph.policy.explain.verification_explanation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.explain.verification_explanation
   :members:
   :show-inheritance:

ralph.policy.render
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.policy.render
   :members:
   :show-inheritance:

Pipeline
--------

The pipeline group owns the Ralph-loop runtime: state model, reducer,
effect router, phase agent handlers, and the run loop. Effects are
declared in TOML and routed through ``ralph/pipeline/effect_router.py``
to handlers under ``ralph/pipeline/parallel/``, ``ralph/pipeline/effects/``,
and ``ralph/pipeline/recovery/`` (covered by their own groups). See
:doc:`concepts` for the loop model and :doc:`concepts` for how
phases route between planning, development, commit, and analysis.

ralph.pipeline
~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline
   :no-members:


ralph.pipeline.checkpoint
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.checkpoint
   :members:
   :show-inheritance:

ralph.pipeline.cooldown_wait_context
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.cooldown_wait_context
   :members:
   :show-inheritance:

ralph.pipeline.cycle_timing
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.cycle_timing
   :members:
   :show-inheritance:

ralph.pipeline.effects
~~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.pipeline.effects re-exports from its effect modules; using
   :no-members: avoids duplicate cross-reference warnings.

.. automodule:: ralph.pipeline.effects
   :no-members:

ralph.pipeline.effects.commit_effect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effects.commit_effect
   :members:
   :show-inheritance:

ralph.pipeline.effects.commit_review_reject_effect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effects.commit_review_reject_effect
   :members:
   :show-inheritance:

ralph.pipeline.effects.empty_commit_effect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effects.empty_commit_effect
   :members:
   :show-inheritance:

ralph.pipeline.effects.exhausted_analysis_phase_advance_effect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effects.exhausted_analysis_phase_advance_effect
   :members:
   :show-inheritance:

ralph.pipeline.effects.exit_failure_effect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effects.exit_failure_effect
   :members:
   :show-inheritance:

ralph.pipeline.effects.exit_success_effect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effects.exit_success_effect
   :members:
   :show-inheritance:

ralph.pipeline.effects.fan_out_effect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effects.fan_out_effect
   :members:
   :show-inheritance:

ralph.pipeline.effects.invoke_agent_effect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effects.invoke_agent_effect
   :members:
   :show-inheritance:

ralph.pipeline.effects.prepare_prompt_effect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effects.prepare_prompt_effect
   :members:
   :show-inheritance:

ralph.pipeline.effects.push_effect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effects.push_effect
   :members:
   :show-inheritance:

ralph.pipeline.effects.save_checkpoint_effect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effects.save_checkpoint_effect
   :members:
   :show-inheritance:

ralph.pipeline.events
~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.pipeline.events re-exports from its submodules; using :no-members:
   avoids duplicate cross-reference warnings.

.. automodule:: ralph.pipeline.events
   :no-members:

ralph.pipeline.events.agent_failure_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.events.agent_failure_event
   :members:
   :show-inheritance:

ralph.pipeline.events.analysis_decision_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.events.analysis_decision_event
   :members:
   :show-inheritance:

ralph.pipeline.events.commit_residual_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.events.commit_residual_event
   :members:
   :show-inheritance:

ralph.pipeline.events.execution_result_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.events.execution_result_event
   :members:
   :show-inheritance:

ralph.pipeline.events.phase_failure_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.events.phase_failure_event
   :members:
   :show-inheritance:

ralph.pipeline.events.pipeline_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.events.pipeline_event
   :members:
   :show-inheritance:

ralph.pipeline.events.post_fanout_verification_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.events.post_fanout_verification_event
   :members:
   :show-inheritance:

ralph.pipeline.events.publication_gate_failed_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.events.publication_gate_failed_event
   :members:
   :show-inheritance:

ralph.pipeline.events.worker_completed_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.events.worker_completed_event
   :members:
   :show-inheritance:

ralph.pipeline.events.worker_failed_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.events.worker_failed_event
   :members:
   :show-inheritance:

ralph.pipeline.events.worker_started_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.events.worker_started_event
   :members:
   :show-inheritance:

ralph.pipeline.handoffs
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.handoffs
   :members:
   :show-inheritance:

ralph.pipeline.landing_past_checkout
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.landing_past_checkout
   :members:
   :show-inheritance:

ralph.pipeline.open_operation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.open_operation
   :members:
   :show-inheritance:

ralph.pipeline.loopback
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.loopback
   :members:
   :show-inheritance:

ralph.pipeline.phase_entry_cleaner
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.phase_entry_cleaner
   :members:
   :show-inheritance:

ralph.pipeline.one_run_per_folder
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.one_run_per_folder
   :members:
   :show-inheritance:

ralph.pipeline.orchestrator
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.orchestrator
   :members:
   :show-inheritance:

ralph.pipeline.parallel
~~~~~~~~~~~~~~~~~~~~~~~

.. deprecated::
   The ``ralph.pipeline.parallel`` package, ``ralph_fan_out`` dispatch mode,
   and ``max_parallel_workers`` configure the legacy Ralph-orchestrated
   worker path. Parallelism is now owned by the developer agent's own
   sub-agents. See `Deprecated: Ralph-orchestrated workers <concepts.html#deprecated-ralph-orchestrated-workers>`__.

.. automodule:: ralph.pipeline.parallel
   :no-members:

ralph.pipeline.parallel.coordinator
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.parallel.coordinator
   :members:
   :show-inheritance:

ralph.pipeline.parallel.mode
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.parallel.mode
   :members:
   :show-inheritance:

ralph.pipeline.parallel.worker_manifest
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.parallel.worker_manifest
   :members:
   :show-inheritance:

ralph.pipeline.parallel.worker_runtime
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.parallel.worker_runtime
   :members:
   :show-inheritance:

ralph.pipeline.parallel.scheduler
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.parallel.scheduler
   :members:
   :show-inheritance:

ralph.pipeline.parallel.worker_session
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.parallel.worker_session
   :members:
   :show-inheritance:

ralph.pipeline.parallel.parallel_execution_mode
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.parallel.parallel_execution_mode
   :members:
   :show-inheritance:

ralph.pipeline.progress
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.progress
   :members:
   :show-inheritance:

ralph.pipeline.reducer
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.reducer
   :members:
   :show-inheritance:

ralph.pipeline.rollback_baseline
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.rollback_baseline
   :members:
   :show-inheritance:

ralph.pipeline.refusal_words
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.refusal_words
   :members:
   :show-inheritance:

ralph.pipeline.refused_fallback
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.refused_fallback
   :members:
   :show-inheritance:

ralph.pipeline.retry_diagnostic
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.retry_diagnostic
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate

ralph.pipeline.auto_integrate_precondition
------------------------------------------

.. automodule:: ralph.pipeline.auto_integrate_precondition
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_backup_refs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_backup_refs
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_recovery_terminal
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_recovery_terminal
   :members:
   :exclude-members: TerminalStateViolationError
   :show-inheritance:

ralph.pipeline.auto_integrate_terminal
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_terminal
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_backoff
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_backoff
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_boundary
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_boundary
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_boundary_refresh
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_boundary_refresh
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.pipeline.conflict_resolution re-exports from its submodules; using
   :no-members: avoids duplicate cross-reference warnings.

.. automodule:: ralph.pipeline.conflict_resolution
   :no-members:

ralph.pipeline.config_file_fingerprint
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.config_file_fingerprint
   :members:
   :show-inheritance:
   :no-index:

ralph.pipeline.config_file_fingerprint_watcher
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.config_file_fingerprint_watcher
   :members:
   :show-inheritance:

ralph.pipeline.integration_diagnostic
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_diagnostic
   :members:
   :show-inheritance:

ralph.pipeline.rebase_resolution_result
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.rebase_resolution_result
   :members:
   :show-inheritance:
   :no-index:

ralph.pipeline.conflict_resolution.auto_merged_paths
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.auto_merged_paths
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.conflict_facts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.conflict_facts
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.conflict_versions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.conflict_versions
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.abort
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.abort

ralph.pipeline.conflict_resolution.invoker
------------------------------------------

.. automodule:: ralph.pipeline.conflict_resolution.invoker

ralph.pipeline.conflict_resolution.pipeline_entrypoints
-------------------------------------------------------

.. automodule:: ralph.pipeline.conflict_resolution.pipeline_entrypoints
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.graph
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.graph
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.prompt
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.prompt
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.status
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.status
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.unfinished_round
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.unfinished_round
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.worktree_observer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.worktree_observer
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.git_worktree_observer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.git_worktree_observer
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.session
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.session
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.resolver_health
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.resolver_health
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.resolver_cooldown_text
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.resolver_cooldown_text
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.driver
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.driver
   :members:
   :exclude-members: ResolutionAction, select_resolution_action
   :show-inheritance:

ralph.pipeline.conflict_resolution.attempt_fault
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.attempt_fault
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.progress
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.progress
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.sight
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.sight
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.resolution_action
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.resolution_action
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.gitlink_policy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.gitlink_policy
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.rebase_loop
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.rebase_loop
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.declared_deletions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.declared_deletions
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.deletion_entry
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.deletion_entry
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.deterministic_resolution
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.deterministic_resolution
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.interrupted_round
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.interrupted_round
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.state_before_agent
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.state_before_agent
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.stray_paths
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.stray_paths
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.ort_residue
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.ort_residue
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.round_verdict
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.round_verdict
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.round_status
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.round_status
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.operator_cap
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.operator_cap
   :members:
   :show-inheritance:

ralph.pipeline.conflict_resolution.chain_candidates
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.conflict_resolution.chain_candidates
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_conflict_budget
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_conflict_budget
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_budget_seam
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_budget_seam
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_context
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_context
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_catchup
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_catchup
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_catchup_coordination
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_catchup_coordination
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_ff
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_ff
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_outcome
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_outcome
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_rebase_merge
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_rebase_merge
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_record
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_record

ralph.pipeline.auto_integrate_record_store
------------------------------------------

.. automodule:: ralph.pipeline.auto_integrate_record_store
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_transition
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_transition
   :members:
   :show-inheritance:

ralph.pipeline.operation_evidence
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.operation_evidence
   :members:
   :show-inheritance:

ralph.pipeline.operation_evidence_collector
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.operation_evidence_collector

ralph.pipeline.operation_evidence_verdict
-----------------------------------------

.. automodule:: ralph.pipeline.operation_evidence_verdict
   :members:
   :show-inheritance:

ralph.pipeline.operation_evidence_memory
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.operation_evidence_memory
   :members:
   :show-inheritance:

ralph.pipeline.operation_fact
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.operation_fact
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_resolve
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_resolve
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_agent
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_agent
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_recovery
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_recovery
   :members:
   :exclude-members: TerminalStateViolationError
   :show-inheritance:

ralph.pipeline.auto_integrate_planning
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_planning
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_transaction
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_transaction
   :members:
   :show-inheritance:

ralph.pipeline.lead_resume_note
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.lead_resume_note
   :members:
   :show-inheritance:

ralph.pipeline.lease_outcome_kind
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.lease_outcome_kind
   :members:
   :show-inheritance:

ralph.pipeline.lease_unknown_reason
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.lease_unknown_reason
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_refresh
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_refresh
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_remote_sync
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_remote_sync
   :members:
   :show-inheritance:

ralph.pipeline.integration_remote_actions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.integration_remote_actions
   :members:
   :show-inheritance:

ralph.pipeline.auto_integrate_sync
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.auto_integrate_sync
   :members:
   :show-inheritance:

ralph.pipeline.runner
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.runner
   :members:
   :show-inheritance:

ralph.pipeline.activity_stream
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.activity_stream
   :members:
   :show-inheritance:

ralph.pipeline.effect_executor
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effect_executor
   :members:
   :show-inheritance:

ralph.pipeline.effect_router
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.effect_router
   :members:
   :show-inheritance:

ralph.pipeline.chain_identity
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.chain_identity
   :members:
   :show-inheritance:

ralph.pipeline.fan_out
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.fan_out
   :members:
   :show-inheritance:

ralph.pipeline.phase_agent_handler
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.phase_agent_handler
   :members:
   :show-inheritance:

ralph.pipeline.phase_rendering
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.phase_rendering
   :members:
   :show-inheritance:

ralph.pipeline.phase_transition
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.phase_transition
   :members:
   :show-inheritance:

ralph.pipeline.previous_agents
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.previous_agents
   :members:
   :show-inheritance:

ralph.pipeline.prompt_prep
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.prompt_prep
   :members:
   :show-inheritance:

ralph.pipeline.no_progress_hold
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.no_progress_hold
   :members:
   :show-inheritance:

ralph.pipeline.no_progress_reroute
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.no_progress_reroute
   :members:
   :show-inheritance:

ralph.pipeline.publication_gate_slots
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.publication_gate_slots
   :members:
   :show-inheritance:

ralph.pipeline.publication_block
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.publication_block
   :members:
   :show-inheritance:

ralph.pipeline.memory_stall
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.memory_stall
   :members:
   :show-inheritance:

ralph.pipeline.planner_gate_notice
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.planner_gate_notice
   :members:
   :show-inheritance:

ralph.pipeline.advisory_gate
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.advisory_gate
   :members:
   :show-inheritance:

ralph.pipeline.own_skill_commit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.own_skill_commit
   :members:
   :show-inheritance:

ralph.pipeline.publication_gate
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.publication_gate
   :members:
   :show-inheritance:

ralph.project_policy.open_points
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.open_points
   :members:
   :show-inheritance:

ralph.project_policy.development_set_aside
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.development_set_aside
   :members:
   :show-inheritance:

ralph.project_policy.integration_recovery
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.integration_recovery
   :members:
   :show-inheritance:

ralph.process.open_files
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.open_files
   :members:
   :show-inheritance:

ralph.project_policy.landing_copies
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.landing_copies
   :members:
   :show-inheritance:

ralph.project_policy.landing_lock
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.landing_lock
   :members:
   :show-inheritance:

ralph.project_policy.landing_recovery
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.landing_recovery
   :members:
   :show-inheritance:

ralph.project_policy.stash_drop
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.stash_drop
   :members:
   :show-inheritance:

ralph.cli.commands.stopped_run
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.cli.commands.stopped_run
   :members:
   :show-inheritance:

ralph.project_policy.resumed_development
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.resumed_development
   :members:
   :show-inheritance:

ralph.project_policy.put_back_facts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.put_back_facts
   :members:
   :show-inheritance:

ralph.project_policy.restored_work
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.restored_work
   :members:
   :show-inheritance:

ralph.project_policy.verify_command
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.verify_command
   :members:
   :show-inheritance:

ralph.pipeline.gate_analysis_notice
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_analysis_notice
   :members:
   :show-inheritance:

ralph.pipeline.gate_declaration
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_declaration
   :members:
   :show-inheritance:

ralph.pipeline.gate_failure_lines
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_failure_lines
   :members:
   :show-inheritance:

ralph.pipeline.cpu_pressure
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.cpu_pressure
   :members:
   :show-inheritance:

ralph.pipeline.design_review_notice
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.design_review_notice
   :members:
   :show-inheritance:

ralph.pipeline.gate_execution
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_execution
   :members:
   :show-inheritance:

ralph.pipeline.gate_fallout
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_fallout
   :members:
   :show-inheritance:

ralph.pipeline.gate_memory_facts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_memory_facts
   :members:
   :show-inheritance:

ralph.pipeline.gate_killed_scenarios
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_killed_scenarios
   :members:
   :show-inheritance:

ralph.pipeline.gate_listed_names
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_listed_names
   :members:
   :show-inheritance:

ralph.pipeline.gate_loop_phase
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_loop_phase
   :members:
   :show-inheritance:

ralph.pipeline.gate_passed_since
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_passed_since
   :members:
   :show-inheritance:

ralph.pipeline.gate_passes
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_passes
   :members:
   :show-inheritance:

ralph.pipeline.gate_record_fields
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_record_fields
   :members:
   :show-inheritance:

ralph.pipeline.gate_repeat
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_repeat
   :members:
   :show-inheritance:

ralph.pipeline.gate_time_facts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_time_facts
   :members:
   :show-inheritance:

ralph.pipeline.gate_wrapper_exits
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_wrapper_exits
   :members:
   :show-inheritance:

ralph.pipeline.gate_checked_commit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_checked_commit
   :members:
   :show-inheritance:

ralph.pipeline.gate_planner_text
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_planner_text
   :members:
   :show-inheritance:

ralph.pipeline.gate_result_of_another_state
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_result_of_another_state
   :members:
   :show-inheritance:

ralph.pipeline.gate_stopped_lanes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_stopped_lanes
   :members:
   :show-inheritance:

ralph.pipeline.gate_time_limit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_time_limit
   :members:
   :show-inheritance:

ralph.pipeline.gate_warnings
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_warnings
   :members:
   :show-inheritance:

ralph.pipeline.gate_output
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_output
   :members:
   :show-inheritance:

ralph.pipeline.publication_gate_run
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.publication_gate_run
   :members:
   :show-inheritance:

ralph.pipeline.factory
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.factory
   :members:
   :show-inheritance:

ralph.pipeline.run_loop
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.run_loop
   :members:
   :show-inheritance:

ralph.pipeline.proposal_author
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.proposal_author
   :members:
   :show-inheritance:

ralph.pipeline.uncharged_time
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.uncharged_time
   :members:
   :show-inheritance:

ralph.pipeline.run_time_report
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.run_time_report
   :members:
   :show-inheritance:

ralph.pipeline.state_init
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.state_init
   :members:
   :show-inheritance:

ralph.pipeline.waiting_dispatch
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.waiting_dispatch
   :members:
   :show-inheritance:

ralph.pipeline.agent_retry_decision
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.agent_retry_decision
   :members:
   :show-inheritance:

ralph.pipeline.agent_retry_intent
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.agent_retry_intent
   :members:
   :show-inheritance:

ralph.pipeline.request_rate_pause
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.request_rate_pause
   :members:
   :show-inheritance:

ralph.pipeline.retryable_failure
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.retryable_failure
   :members:
   :show-inheritance:

ralph.pipeline.watchdog_fire_record
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.watchdog_fire_record
   :members:
   :show-inheritance:

ralph.pipeline.stalled_retained_hold
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.stalled_retained_hold
   :members:
   :show-inheritance:

ralph.pipeline.state
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.state
   :members:
   :show-inheritance:
   :no-index:

ralph.pipeline.work_units
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.work_units
   :members:
   :show-inheritance:

ralph.pipeline.worker_state
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.worker_state
   :members:
   :show-inheritance:

ralph.pipeline.exhausted_analysis_bypass_result
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.exhausted_analysis_bypass_result
   :members:
   :show-inheritance:

ralph.pipeline.exhausted_analysis_skip
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.exhausted_analysis_skip
   :members:
   :show-inheritance:

ralph.pipeline.state_models
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.state_models
   :members:
   :show-inheritance:

ralph.pipeline.work_unit
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.work_unit
   :members:
   :show-inheritance:

ralph.pipeline.worker_status
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.worker_status
   :members:
   :show-inheritance:

Skills
------

This group owns the shipped artifact skills and the helpers that install and
update them. The artifact skill content lives under
``ralph/skills/content/`` and is listed in ``BASELINE_SKILL_NAMES`` in
``ralph/skills/_content.py``; the set is DERIVED from the pipeline's
canonical artifact-type registry, and the ``audit_artifact_skill_types``
verify step fails the gate when the two drift apart. The manager
(``ralph/skills/manager.py``) handles install, adoption, and the
deterministic auto-commit contract enforced by
``ralph/testing/audit_skill_auto_commit.py`` (verify step 18).

``ralph/skills/upstream.py`` refreshes the four universal skills
(``test-driven-development``, ``systematic-debugging``,
``verification-before-completion`` from ``obra/superpowers``, and
``antislop`` from ``miqdadbadjuber/anti-slop``) at release tags, into the
user-global skill roots. It
is fail-soft, rate-limited to one attempt per day, and preserves a skill
the user has edited. ``ralph/skills/gating.py`` owns the kill switches that
silence it: the ``RALPH_DISABLE_SKILL_UPDATES`` environment variable and
the ``[skills] universal_updates_enabled`` config key.

ralph.skills
~~~~~~~~~~~~

.. automodule:: ralph.skills
   :members:
   :show-inheritance:

ralph.skills.manager
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.skills.manager
   :members:
   :show-inheritance:

ralph.skills.upstream
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.skills.upstream
   :members:
   :show-inheritance:

ralph.skills.resolver
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.skills.resolver
   :members:
   :show-inheritance:

ralph.skills.gating
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.skills.gating
   :members:
   :show-inheritance:

Git
---

The Git group bundles the GitPython-backed repository operations used by
the runtime: status, diff, log, show, rebase, hooks, subprocess runner,
and the commit-review helpers that ship under ``ralph/git/commit_review.py``.
Every blocking call in this group uses a bounded timeout via
``ralph/git/subprocess_runner.run_git``; see the bounded-subprocess
contract in `docs/agents/verification.md
<https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/agents/verification.md>`__.

ralph.git.commit_record
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.commit_record
   :members:
   :show-inheritance:

ralph.git.agent_state
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.agent_state
   :members:
   :show-inheritance:

ralph.git.held_back_files
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.held_back_files
   :members:
   :show-inheritance:

ralph.git.worktree_snapshot
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.worktree_snapshot
   :members:
   :show-inheritance:

ralph.git.saved_local_files
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.saved_local_files
   :members:
   :show-inheritance:

ralph.git.ignored_local_files
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.ignored_local_files
   :members:
   :show-inheritance:

ralph.git.worktree_state
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.worktree_state
   :members:
   :show-inheritance:

ralph.git.write_leftovers
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.write_leftovers
   :members:
   :show-inheritance:

ralph.git.commit_review
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.commit_review
   :members:
   :show-inheritance:

ralph.git.changes_unknown_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.changes_unknown_error
   :members:
   :show-inheritance:

ralph.git.git_file_list
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.git_file_list
   :members:
   :show-inheritance:

ralph.git.git_operation_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.git_operation_error
   :members:
   :show-inheritance:

ralph.git.commit_tree_mismatch_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.commit_tree_mismatch_error
   :members:
   :show-inheritance:

ralph.git.proposal_seal
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.proposal_seal
   :members:
   :show-inheritance:

ralph.git.proposal_seal_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.proposal_seal_error
   :members:
   :show-inheritance:

ralph.git.private_key_text
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.private_key_text
   :members:
   :show-inheritance:

ralph.git.proposal_preflight_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.proposal_preflight_error
   :members:
   :show-inheritance:

ralph.git.diff_entry
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.diff_entry
   :members:
   :show-inheritance:

ralph.git.scoped_auto_commit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.scoped_auto_commit
   :members:
   :show-inheritance:

----

Phases
------

This group holds the per-phase logic: analysis (``ralph/phases/analysis.py``),
artifact-required checks (``required_artifacts``), commit / commit-review
/ commit-logging, execution, integrity, review, verification, and timing.
Each phase maps to a TOML block under ``[blocks.*]`` in the bundled
``ralph/policy/defaults/pipeline.toml``. See :doc:`concepts` for how
phase transitions are wired and :doc:`advanced-pipeline-configuration`
for extending the phase graph.

ralph.phases
~~~~~~~~~~~~

.. automodule:: ralph.phases
   :no-members:

ralph.phases.analysis
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.analysis
   :members:
   :show-inheritance:

ralph.phases.artifact_freshness
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.artifact_freshness
   :members:
   :show-inheritance:

ralph.phases.artifacts
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.artifacts
   :members:
   :show-inheritance:

ralph.phases.commit
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.commit
   :members:
   :show-inheritance:

ralph.phases.commit_review
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.commit_review
   :members:
   :show-inheritance:

ralph.phases.commit_review_sent_back
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.commit_review_sent_back
   :members:
   :show-inheritance:

ralph.phases.lint_bypass_reason
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.lint_bypass_reason
   :members:
   :show-inheritance:

ralph.phases.oversized_binary_notice
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.oversized_binary_notice
   :members:
   :show-inheritance:

ralph.phases.agent_commit_fold
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.agent_commit_fold
   :members:
   :show-inheritance:

ralph.phases.landed_revert_review
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.landed_revert_review
   :members:
   :show-inheritance:

ralph.phases.policy_churn_review
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.policy_churn_review
   :members:
   :show-inheritance:

ralph.phases.commit_logging
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.commit_logging
   :members:
   :show-inheritance:

ralph.phases.execution
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.execution
   :members:
   :show-inheritance:

ralph.phases.integrity
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.integrity
   :members:
   :show-inheritance:

ralph.phases.required_artifacts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.required_artifacts
   :members:
   :show-inheritance:

ralph.phases.review
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.review
   :members:
   :show-inheritance:

ralph.phases.verification
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.verification
   :members:
   :show-inheritance:

ralph.phases.timing
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.phases.timing
   :members:
   :show-inheritance:

Agents
------

This is the largest group: it owns the built-in agent catalog, the
executor protocol and subprocess adapter, the parsers for every
supported agent (Claude, Codex, OpenCode, Nanocoder, AGY, Pi), the
execution strategies, and the activity-aware idle watchdog with its
post-exit sibling. See :doc:`agents` for the selection and trust story,
:doc:`concepts` for the timeout model, and
:doc:`agent-compatibility` for the supported-agent matrix.

ralph.agents
~~~~~~~~~~~~

.. automodule:: ralph.agents
   :no-members:

ralph.agents.activity
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.activity
   :members:
   :show-inheritance:

ralph.agents.agent_activity_kind
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.agent_activity_kind
   :members:
   :show-inheritance:

ralph.agents.agent_chain
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.agent_chain
   :members:
   :show-inheritance:

ralph.agents.agent_entry
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.agent_entry
   :members:
   :show-inheritance:

ralph.agents.agy_auth_vault
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.agy_auth_vault
   :members:
   :show-inheritance:

ralph.agents.clock
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.clock
   :members:
   :show-inheritance:

ralph.agents.host_login_guard
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.host_login_guard
   :members:
   :show-inheritance:

ralph.agents.drain_not_bound_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.drain_not_bound_error
   :members:
   :show-inheritance:

ralph.agents.display_capabilities
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.display_capabilities
   :members:
   :show-inheritance:

ralph.agents.display_capability_stance
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.display_capability_stance
   :members:
   :show-inheritance:

ralph.agents.executor_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.executor_error
   :members:
   :show-inheritance:

ralph.agents.system_clock
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.system_clock
   :members:
   :show-inheritance:

ralph.agents.watch_capacity
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.watch_capacity
   :members:
   :show-inheritance:

ralph.agents.watch_refusal
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.watch_refusal
   :members:
   :show-inheritance:

ralph.agents.watchdog_fire_reason
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.watchdog_fire_reason
   :members:
   :show-inheritance:

ralph.agents.unknown_agent_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.unknown_agent_error
   :members:
   :show-inheritance:

ralph.agents.builtin_spec
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.builtin_spec
   :members:
   :show-inheritance:

ralph.agents.builtin
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.builtin
    :members:

ralph.agents.provider_limit_texts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.provider_limit_texts
   :members:
   :show-inheritance:

ralph.agents.registry_types
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.registry_types
   :members:
   :show-inheritance:

ralph.agents.idle_watchdog_kill
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.idle_watchdog_kill
   :members:
   :show-inheritance:

ralph.agents.worker_result
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.worker_result
   :members:
   :show-inheritance:

ralph.agents.availability
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.availability
   :members:
   :show-inheritance:

ralph.agents.agent_install_links
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.agent_install_links
   :members:
   :show-inheritance:

ralph.agents.chain
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.chain
   :members:
   :show-inheritance:

ralph.agents.completion_signals
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.completion_signals
   :members:
   :show-inheritance:

ralph.agents.execution_state
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.agents.execution_state re-exports from its submodules;
   using :no-members: avoids duplicate cross-reference warnings.

.. automodule:: ralph.agents.execution_state
   :no-members:

ralph.agents.execution_state.agy_worker_runs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.execution_state.agy_worker_runs
   :members:
   :show-inheritance:

ralph.agents.execution_state.agent_execution_state
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.execution_state.agent_execution_state
   :members:
   :show-inheritance:

ralph.agents.execution_state.claude_execution_strategy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.execution_state.claude_execution_strategy
   :members:
   :show-inheritance:

ralph.agents.execution_state.claude_interactive_execution_strategy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.execution_state.claude_interactive_execution_strategy
   :members:
   :show-inheritance:

ralph.agents.execution_state.codex_children
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.execution_state.codex_children
   :members:
   :show-inheritance:

ralph.agents.execution_state.codex_session_files
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.execution_state.codex_session_files
   :members:
   :show-inheritance:

ralph.agents.execution_state.generic_execution_strategy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.execution_state.generic_execution_strategy
   :members:
   :show-inheritance:

ralph.agents.execution_state.opencode_execution_strategy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.execution_state.opencode_execution_strategy
   :members:
   :show-inheritance:

ralph.agents.execution_state.child_quiet_time
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.execution_state.child_quiet_time
   :members:
   :show-inheritance:

ralph.agents.execution_state.pi_worker_runs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.execution_state.pi_worker_runs
   :members:
   :show-inheritance:

ralph.agents.execution_state.working_children
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.execution_state.working_children
   :members:
   :show-inheritance:

ralph.agents.executor
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.executor
   :members:
   :show-inheritance:

ralph.agents.idle_watchdog
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.agents.idle_watchdog re-exports from its submodules;
   using :no-members: avoids duplicate cross-reference warnings.

.. automodule:: ralph.agents.idle_watchdog
   :no-members:

ralph.agents.idle_watchdog.command_tools
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.idle_watchdog.command_tools
   :members:
   :show-inheritance:

ralph.agents.idle_watchdog.corroboration_snapshot
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.idle_watchdog.corroboration_snapshot
   :members:
   :show-inheritance:

ralph.agents.idle_watchdog.idle_watchdog
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.idle_watchdog.idle_watchdog
   :members:
   :show-inheritance:

ralph.agents.idle_watchdog.open_command
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.idle_watchdog.open_command
   :members:
   :show-inheritance:

ralph.agents.idle_watchdog.repetition_tracker
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.idle_watchdog.repetition_tracker
   :members:
   :show-inheritance:

ralph.agents.idle_watchdog.timeout_policy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.idle_watchdog.timeout_policy
   :members:
   :show-inheritance:

ralph.agents.idle_watchdog.waiting_status_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.idle_watchdog.waiting_status_event
   :members:
   :show-inheritance:

ralph.agents.idle_watchdog.waiting_status_kind
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.idle_watchdog.waiting_status_kind
   :members:
   :show-inheritance:

ralph.agents.idle_watchdog.watchdog_fire_reason
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.idle_watchdog.watchdog_fire_reason
   :members:
   :show-inheritance:

ralph.agents.idle_watchdog.watchdog_verdict
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.idle_watchdog.watchdog_verdict
   :members:
   :show-inheritance:

ralph.agents.invoke
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke
   :members:
   :show-inheritance:
   :noindex:

ralph.agents.invoke.attempt_supervision
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.attempt_observation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.attempt_observation
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.attempt_supervisor
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.attempt_supervisor
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.broken_agent_timeout_observed
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.broken_agent_timeout_observed
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.completion_observed
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.completion_observed
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.interactive_completion_observed
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.interactive_completion_observed
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.observation_record
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.observation_record
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.operator_interrupt_observed
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.operator_interrupt_observed
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.post_exit_hang_observed
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.post_exit_hang_observed
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.provider_error_observed
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.provider_error_observed
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.silence_observed
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.silence_observed
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.startup_failure_observed
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.startup_failure_observed
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.teardown_fn
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.teardown_fn
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.terminal_startup_error_observed
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.terminal_startup_error_observed
   :members:
   :show-inheritance:

ralph.agents.invoke.attempt_supervision.termination_outcome
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.attempt_supervision.termination_outcome
   :members:
   :show-inheritance:

ralph.agents.invoke._completion_exit_logging
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke._completion_exit_logging
   :members:
   :show-inheritance:

ralph.agents.invoke._completion_failures
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke._completion_failures
   :members:
   :show-inheritance:

ralph.agents.invoke._completion_options
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke._completion_options
   :members:
   :show-inheritance:

ralph.agents.invoke._completion_supervision
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke._completion_supervision
   :members:
   :show-inheritance:

ralph.agents.invoke._completion_termination
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke._completion_termination
   :members:
   :show-inheritance:

ralph.agents.invoke._completion_verdicts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke._completion_verdicts
   :members:
   :show-inheritance:

ralph.agents.invoke.agent_scratch
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.agent_scratch
   :members:
   :show-inheritance:

ralph.agents.invoke.agent_scratch_in_use
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.agent_scratch_in_use
   :members:
   :show-inheritance:

ralph.agents.invoke.agent_scratch_reclaim
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.agent_scratch_reclaim
   :members:
   :show-inheritance:

ralph.agents.invoke.agent_temp_dir
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.agent_temp_dir
   :members:
   :show-inheritance:

ralph.agents.invoke.agent_search_env
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.agent_search_env
   :members:
   :show-inheritance:

ralph.agents.invoke.busy_descendants
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.busy_descendants
   :members:
   :show-inheritance:

ralph.agents.invoke.pi_subagent_runs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.pi_subagent_runs
   :members:
   :show-inheritance:

ralph.agents.invoke.completion_quiesce
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.completion_quiesce
   :members:
   :show-inheritance:

ralph.agents.invoke.completion_quiesce_decision
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.completion_quiesce_decision
   :members:
   :show-inheritance:

ralph.agents.invoke.idle_diagnostic
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.idle_diagnostic
   :members:
   :show-inheritance:

ralph.agents.invoke.opencode_subagent_sessions.aborted_subagents
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.opencode_subagent_sessions.aborted_subagents
   :members:
   :show-inheritance:

ralph.agents.invoke.lost_change_rescan
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.lost_change_rescan
   :members:
   :show-inheritance:

ralph.agents.invoke.missed_workspace_changes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.missed_workspace_changes
   :members:
   :show-inheritance:

ralph.agents.invoke.move_safe_observer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.move_safe_observer
   :members:
   :show-inheritance:

ralph.agents.invoke.opencode_subagent_sessions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.opencode_subagent_sessions
   :members:
   :show-inheritance:

ralph.agents.invoke.raw_transcript_attempt
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.raw_transcript_attempt
   :members:
   :show-inheritance:

ralph.agents.invoke.watchdog_event_queue
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.watchdog_event_queue
   :members:
   :show-inheritance:

ralph.agents.invoke.watchdog_observer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.watchdog_observer
   :members:
   :show-inheritance:

ralph.agents.parsers
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers
   :no-members:

ralph.agents.parsers.agy
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.agy
   :members:
   :show-inheritance:

ralph.agents.parsers.base
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.base
   :members:
   :show-inheritance:

ralph.agents.parsers.claude
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.claude
   :members:
   :show-inheritance:

ralph.agents.parsers.codex
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.codex
   :members:
   :show-inheritance:

ralph.agents.parsers.content_channel
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.content_channel
   :members:
   :show-inheritance:

ralph.agents.parsers.cursor
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.cursor
   :members:
   :show-inheritance:

ralph.agents.parsers.gemini
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.gemini
   :members:
   :show-inheritance:

ralph.agents.parsers.generic
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.generic
   :members:
   :show-inheritance:

ralph.agents.parsers.kimi
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.kimi
   :members:
   :show-inheritance:

ralph.agents.parsers.line_channel
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.line_channel
   :members:
   :show-inheritance:

ralph.agents.parsers.nanocoder
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.nanocoder
   :members:
   :show-inheritance:

ralph.agents.parsers.opencode
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.opencode
   :members:
   :show-inheritance:

ralph.agents.parsers.pi
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.pi
   :members:
   :show-inheritance:

ralph.agents.parsers.claude_interactive
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.claude_interactive
   :members:
   :show-inheritance:

ralph.agents.parsers.claude_interactive_transcript_parser
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.claude_interactive_transcript_parser
   :members:
   :show-inheritance:

ralph.agents.parsers.agent_output_line
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.agent_output_line
   :members:
   :show-inheritance:

ralph.agents.parsers.interactive_transcript_event
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.interactive_transcript_event
   :members:
   :show-inheritance:

ralph.agents.parsers.subagent_launch
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.subagent_launch
   :members:
   :show-inheritance:

ralph.agents.parsers.text_accumulator
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.parsers.text_accumulator
   :members:
   :show-inheritance:

ralph.agents.answer_cut_off
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.answer_cut_off
   :members:
   :show-inheritance:

ralph.agents.registry
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.registry
   :members:
   :show-inheritance:

ralph.agents.subprocess_executor
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.subprocess_executor
   :members:
   :show-inheritance:

ralph.agents.timeout_clock
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.timeout_clock
   :members:
   :show-inheritance:

----

MCP
---

The MCP group is the bridge between the agent and the workspace: it
exposes the in-process ``ralph-workflow`` MCP server, the upstream
proxy for third-party MCP servers, the tool surface
(read_file / write_file / exec / git_read / websearch / webvisit /
artifact submit / plan draft edit), the canonical artifact-submission
contract, and the multimodal (image / audio / video / PDF) capability
detection. See :doc:`mcp-architecture` for the runtime topology and
:doc:`artifacts` for the artifact-submission contract.

ralph.mcp
~~~~~~~~~

.. automodule:: ralph.mcp
   :no-members:

ralph.mcp.bridge_diagnostics
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.bridge_diagnostics
   :members:
   :show-inheritance:

ralph.mcp.artifacts
~~~~~~~~~~~~~~~~~~~

.. Note: ralph.mcp.artifacts re-exports from its submodules;
   using :no-members: avoids duplicate object warnings.

.. automodule:: ralph.mcp.artifacts
   :no-members:

ralph.mcp.artifacts.audit_adapter
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.audit_adapter
   :members:
   :show-inheritance:

ralph.mcp.artifacts.canonical_submit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.canonical_submit
   :members:
   :show-inheritance:

ralph.mcp.artifacts.citation_verifier
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.citation_verifier
   :members:
   :show-inheritance:

ralph.mcp.artifacts.commit_message
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.commit_message
   :members:
   :show-inheritance:

ralph.mcp.artifacts.commit_message_ir
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.commit_message_ir
   :members:
   :show-inheritance:

ralph.mcp.artifacts.commit_message_normalizer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.commit_message_normalizer
   :members:
   :show-inheritance:

ralph.mcp.artifacts.completion_receipts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.completion_receipts
   :members:
   :show-inheritance:

ralph.mcp.artifacts.development_result
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.development_result
   :members:
   :show-inheritance:

ralph.mcp.artifacts.file_backend
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.file_backend
   :members:
   :show-inheritance:

ralph.mcp.artifacts.format_docs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.format_docs
   :members:
   :show-inheritance:

ralph.mcp.artifacts.idempotent_write
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.idempotent_write
   :members:
   :show-inheritance:

ralph.mcp.artifacts.handoffs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.handoffs
   :members:
   :show-inheritance:

ralph.mcp.artifacts.history
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.history
   :members:
   :show-inheritance:

ralph.mcp.artifacts.md_draft_io
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.md_draft_io
   :members:
   :show-inheritance:

ralph.mcp.artifacts.mixed_capture_sets
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.mixed_capture_sets
   :members:
   :show-inheritance:

ralph.mcp.artifacts.submission_checks
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.submission_checks
   :members:
   :show-inheritance:

ralph.mcp.artifacts.plan
~~~~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.mcp.artifacts.plan re-exports from its submodules;
   using :no-members: avoids duplicate cross-reference warnings.

.. automodule:: ralph.mcp.artifacts.plan
   :no-members:

ralph.mcp.artifacts.resolver_summaries
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.resolver_summaries
   :members:
   :show-inheritance:

ralph.mcp.artifacts.policy_outcomes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.policy_outcomes
   :members:
   :show-inheritance:

ralph.mcp.artifacts.smoke_test_result
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.smoke_test_result
   :members:
   :show-inheritance:

ralph.mcp.artifacts.product_spec
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.product_spec
   :members:
   :show-inheritance:

ralph.mcp.artifacts.typed_artifacts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.typed_artifacts
   :members:
   :show-inheritance:

ralph.mcp.artifacts.state_db
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.state_db
   :members:
   :show-inheritance:

ralph.mcp.artifacts.markdown
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.markdown
   :no-members:

ralph.mcp.artifacts.markdown.registry
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.markdown.registry
   :members:

ralph.mcp.artifacts.markdown.specs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.markdown.specs
   :no-members:

.. automodule:: ralph.mcp.artifacts.markdown.specs.analysis_decision
   :members:

.. automodule:: ralph.mcp.artifacts.markdown.specs.commit_review
   :members:

.. automodule:: ralph.mcp.artifacts.markdown.specs.commit_message
   :members:

.. automodule:: ralph.mcp.artifacts.markdown.specs.development_result
   :members:

.. automodule:: ralph.mcp.artifacts.markdown.specs.fix_result
   :members:

.. automodule:: ralph.mcp.artifacts.markdown.specs.issues
   :members:

ralph.mcp.artifacts.markdown.specs.run_time_report
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.markdown.specs.run_time_report
   :members:

.. automodule:: ralph.mcp.artifacts.markdown.specs.plan
   :members:

.. automodule:: ralph.mcp.artifacts.markdown.specs.product_spec
   :members:

.. automodule:: ralph.mcp.artifacts.markdown.specs.smoke_test_result
   :members:

ralph.mcp.protocol
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.protocol
   :members:
   :show-inheritance:

ralph.mcp.protocol.capability_mapping
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.protocol.capability_mapping
   :members:
   :show-inheritance:

ralph.mcp.protocol.cycle_deadline_env
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.protocol.cycle_deadline_env
   :members:
   :show-inheritance:

ralph.mcp.protocol.env
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.protocol.env
   :members:
   :show-inheritance:

ralph.mcp.protocol.session
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.protocol.session
   :members:
   :show-inheritance:

ralph.mcp.protocol.startup
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.protocol.startup
   :members:
   :show-inheritance:

ralph.mcp.protocol.transport
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.protocol.transport
   :members:
   :show-inheritance:

ralph.mcp.server
~~~~~~~~~~~~~~~~

.. Note: ralph.mcp.server re-exports from its submodules; using :no-members:
   avoids duplicate object-description warnings.

.. automodule:: ralph.mcp.server
   :no-members:

ralph.mcp.server.file_answer_parts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.file_answer_parts
   :members:
   :show-inheritance:

ralph.mcp.server.first_part
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.first_part
   :members:
   :show-inheritance:

ralph.mcp.server.fitting_answer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.fitting_answer
   :members:
   :show-inheritance:

ralph.mcp.server.factory
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.factory
   :members:
   :show-inheritance:

ralph.mcp.server.factory_impl
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.factory_impl
   :members:
   :show-inheritance:

ralph.mcp.server.lifecycle
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.lifecycle
   :members:
   :show-inheritance:

ralph.mcp.server.process_protection
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.process_protection
   :members:
   :show-inheritance:

ralph.mcp.server.runtime
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.runtime
   :members:
   :show-inheritance:

ralph.mcp.server.runtime_session
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.runtime_session
   :members:
   :show-inheritance:

ralph.mcp.server.session_workspace_root
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.session_workspace_root
   :members:
   :show-inheritance:

ralph.mcp.server.start_stage_files
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.start_stage_files
   :members:
   :show-inheritance:

ralph.mcp.server.call_origin
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.call_origin
   :members:
   :show-inheritance:

ralph.mcp.server.exec_sse_streaming
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.exec_sse_streaming
   :members:
   :show-inheritance:

ralph.mcp.server.__main__
~~~~~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.mcp.server.__main__ is the standalone ``ralph-mcp`` entry point;
   using :no-members: since it contains no public API beyond starting the server.

.. automodule:: ralph.mcp.server.__main__
   :no-members:

ralph.mcp.multimodal
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.multimodal
   :no-members:

ralph.mcp.multimodal.artifacts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.multimodal.artifacts
   :members:
   :show-inheritance:

ralph.mcp.multimodal.capabilities
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.multimodal.capabilities
   :members:
   :show-inheritance:

ralph.mcp.multimodal.errors
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.multimodal.errors
   :members:
   :show-inheritance:

ralph.mcp.multimodal.payload_fields
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.multimodal.payload_fields
   :members:
   :show-inheritance:

ralph.mcp.multimodal.pictured_project
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.multimodal.pictured_project
   :members:
   :show-inheritance:

ralph.mcp.multimodal.resources
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.multimodal.resources
   :members:
   :show-inheritance:

ralph.mcp.effective_session_mcp_plan
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.effective_session_mcp_plan
   :members:
   :show-inheritance:

ralph.mcp.session_plan
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.session_plan
   :members:
   :show-inheritance:

ralph.mcp.tools
~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools
   :members:
   :show-inheritance:

ralph.mcp.tools.answer_limit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.answer_limit
   :members:
   :show-inheritance:

ralph.mcp.tools.artifact
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.artifact
   :members:
   :show-inheritance:

ralph.mcp.tools.md_artifact
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.md_artifact
   :members:
   :show-inheritance:

ralph.mcp.tools.bridge
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.bridge
   :members:
   :show-inheritance:

ralph.mcp.tools.coordination
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.coordination
   :members:
   :show-inheritance:
   :exclude-members: ImageContent

ralph.mcp.tools.exec
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.exec
   :members:
   :show-inheritance:

ralph.mcp.tools.exec_stream_capture
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.exec_stream_capture
   :members:
   :show-inheritance:

ralph.mcp.tools.unsafe_exec
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.unsafe_exec
   :members:
   :show-inheritance:

   The ``raw_exec`` tool is an alias for ``unsafe_exec`` — it uses the same
   handler and exposes the same functionality under a different name.

ralph.mcp.tools.git_read
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.git_read
   :members:
   :show-inheritance:

ralph.mcp.tools.client_tool_names
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.client_tool_names
   :members:
   :show-inheritance:

ralph.mcp.tools.names
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.names
   :members:
   :show-inheritance:

ralph.mcp.tool_contract
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tool_contract
   :members:
   :show-inheritance:

ralph.mcp.tools.websearch
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.websearch
   :members:
   :show-inheritance:

ralph.mcp.tools.webvisit
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.webvisit
   :members:
   :show-inheritance:

ralph.mcp.tools.workspace
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.workspace
   :members:
   :show-inheritance:

ralph.mcp.tools.workspace.searchable_files
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.workspace.searchable_files
   :members:
   :show-inheritance:

ralph.mcp.tools.capability_denied_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. Note: re-exports CapabilityDeniedError from tool_error; :no-index: avoids duplicate object.

.. automodule:: ralph.mcp.tools.capability_denied_error
   :members:
   :no-index:
   :show-inheritance:

ralph.mcp.tools.coordination_session_like
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.coordination_session_like
   :members:
   :show-inheritance:

ralph.mcp.tools.invalid_params_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. Note: re-exports InvalidParamsError from tool_error; :no-index: avoids duplicate object.

.. automodule:: ralph.mcp.tools.invalid_params_error
   :members:
   :no-index:
   :show-inheritance:

ralph.mcp.tools.text_edits
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.text_edits
   :members:
   :show-inheritance:

ralph.mcp.tools.tool_content
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.tool_content
   :members:
   :show-inheritance:

ralph.mcp.tools.tool_error
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.tool_error
   :members:
   :show-inheritance:

ralph.mcp.tools.workspace.capture_in_steps
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.workspace.capture_in_steps
   :members:
   :show-inheritance:

ralph.mcp.tools.workspace.directory_tree
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.workspace.directory_tree
   :members:
   :show-inheritance:

ralph.mcp.tools.workspace.folder_entries
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.workspace.folder_entries
   :members:
   :show-inheritance:

ralph.mcp.tools.workspace.listed_paths
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.workspace.listed_paths
   :members:
   :show-inheritance:

ralph.mcp.tools.workspace.unfinished_capture
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.workspace.unfinished_capture
   :members:
   :show-inheritance:

ralph.mcp.tools.reply_budget
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.reply_budget
   :members:
   :show-inheritance:

ralph.mcp.tools.running_subagents
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.running_subagents
   :members:
   :show-inheritance:

ralph.mcp.tools.tool_result
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.tool_result
   :members:
   :show-inheritance:

ralph.mcp.tools.workspace_like
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.workspace_like
   :members:
   :show-inheritance:

ralph.mcp.transport
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.transport
   :members:
   :show-inheritance:

ralph.mcp.transport.claude
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.transport.claude
   :members:
   :show-inheritance:

ralph.mcp.transport.claude_caller_plugin
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.transport.claude_caller_plugin
   :members:
   :show-inheritance:

ralph.mcp.transport.codex
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.transport.codex
   :members:
   :show-inheritance:

ralph.mcp.transport.common
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.transport.common
   :members:
   :show-inheritance:

ralph.mcp.transport.cursor
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.transport.cursor
   :members:
   :show-inheritance:

ralph.mcp.transport.opencode
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.transport.opencode
   :members:
   :show-inheritance:

ralph.mcp.transport.nanocoder
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.transport.nanocoder
   :members:
   :show-inheritance:

ralph.mcp.transport.pi
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.transport.pi
   :members:
   :show-inheritance:

ralph.mcp.transport.private_config_root
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.transport.private_config_root
   :members:
   :show-inheritance:

ralph.mcp.transport.agy
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.transport.agy
   :members:
   :show-inheritance:

ralph.mcp.transport.kimi
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.transport.kimi
   :members:
   :show-inheritance:

ralph.mcp.upstream
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.upstream
   :members:
   :show-inheritance:

ralph.mcp.upstream.agent_probe
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.upstream.agent_probe
   :members:
   :show-inheritance:

ralph.mcp.upstream.client
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.upstream.client
   :members:
   :show-inheritance:

ralph.mcp.upstream.config
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.upstream.config
   :members:
   :show-inheritance:

ralph.mcp.upstream.models
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.upstream.models
   :members:
   :show-inheritance:

ralph.mcp.upstream.registry
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.upstream.registry
   :members:
   :show-inheritance:

ralph.mcp.upstream.tool_catalog_cache
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.upstream.tool_catalog_cache
   :members:
   :show-inheritance:

ralph.mcp.upstream.validation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.upstream.validation
   :members:
   :show-inheritance:

ralph.mcp.webvisit
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.webvisit
   :members:
   :show-inheritance:

ralph.mcp.webvisit.extractor
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.webvisit.extractor
   :members:
   :show-inheritance:

ralph.mcp.webvisit.fetcher
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.webvisit.fetcher
   :members:
   :show-inheritance:

ralph.mcp.websearch
~~~~~~~~~~~~~~~~~~~

.. Note: ralph.mcp.websearch re-exports from its submodules; using :no-members:
   avoids duplicate object-description warnings.

.. automodule:: ralph.mcp.websearch
   :no-members:

ralph.mcp.websearch.backends
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.mcp.websearch.backends re-exports from its submodules;
   using :no-members: avoids duplicate object warnings.

.. automodule:: ralph.mcp.websearch.backends
   :no-members:

ralph.mcp.websearch.backends.base
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.websearch.backends.base
   :members:
   :show-inheritance:

ralph.mcp.websearch.backends.brave
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.websearch.backends.brave
   :members:
   :show-inheritance:

ralph.mcp.websearch.backends.ddgs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.websearch.backends.ddgs
   :members:
   :show-inheritance:

ralph.mcp.websearch.backends.exa
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.websearch.backends.exa
   :members:
   :show-inheritance:

ralph.mcp.websearch.backends.searxng
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.websearch.backends.searxng
   :members:
   :show-inheritance:

ralph.mcp.websearch.backends.tavily
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.websearch.backends.tavily
   :members:
   :show-inheritance:

ralph.mcp.websearch.secrets
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.websearch.secrets
   :members:
   :show-inheritance:

ralph.mcp.explore
~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore
   :members:
   :show-inheritance:
   :no-index:

ralph.mcp.explore.audit_register
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.audit_register
   :members:
   :show-inheritance:

ralph.mcp.explore.family_baseline
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.family_baseline
   :members:
   :show-inheritance:

ralph.mcp.explore.bench
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.bench
   :members:
   :show-inheritance:

ralph.mcp.explore.reindex_bench
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.mcp.explore.reindex_bench is a standalone ``python -m``
   benchmark CLI for the ``reindex()`` hot path; using :no-members:
   keeps autodoc from introspecting the ``argparse`` ``main`` entry
   point, which is callable but not a public class.

.. automodule:: ralph.mcp.explore.reindex_bench
   :no-members:

ralph.mcp.explore.probe_profile_check
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.mcp.explore.probe_profile_check is a standalone ``python -m``
   ``cProfile`` probe for the ``serving_metadata`` hot path; using :no-members: keeps autodoc from introspecting the
   ``argparse`` ``main`` entry point, which is callable but not a public class.

.. automodule:: ralph.mcp.explore.probe_profile_check
   :no-members:

ralph.mcp.explore.deferred_phases
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.deferred_phases
   :members:
   :show-inheritance:

ralph.mcp.explore.dirty_paths
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.dirty_paths
   :members:
   :show-inheritance:

ralph.mcp.explore.graph
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.graph
   :members:
   :show-inheritance:

ralph.mcp.explore.structure
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.structure
   :members:
   :show-inheritance:

ralph.mcp.explore.index_guard
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.index_guard
   :members:
   :show-inheritance:

ralph.mcp.explore.handlers
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.handlers
   :members:
   :show-inheritance:

ralph.mcp.explore.lifecycle
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.lifecycle
   :members:
   :show-inheritance:

ralph.mcp.explore.pipeline
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.pipeline
   :members:
   :show-inheritance:

ralph.mcp.explore.ranking
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.ranking
   :members:
   :show-inheritance:

ralph.mcp.explore.store
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.store
   :members:
   :show-inheritance:

ralph.mcp.explore.recovery
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.recovery
   :members:
   :show-inheritance:

ralph.mcp.explore.serving
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.explore.serving
   :members:
   :show-inheritance:

Git
---

ralph.git
~~~~~~~~~

.. automodule:: ralph.git
   :members:
   :show-inheritance:

ralph.git.hooks
~~~~~~~~~~~~~~~

.. automodule:: ralph.git.hooks
   :members:
   :show-inheritance:

ralph.git.operations
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.operations
   :members:
   :exclude-members: CommitCreationStatus

ralph.git.exclude_file
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.exclude_file
   :members:
   :show-inheritance:

ralph.git.errors
~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.errors
   :members:
   :show-inheritance:

ralph.git.git_command_queue
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.git_command_queue
   :members:
   :show-inheritance:

ralph.git.git_call_policy
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.git_call_policy
   :members:
   :show-inheritance:

ralph.git._files_taken_away
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git._files_taken_away
   :members:
   :show-inheritance:

ralph.git._said_once
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git._said_once
   :members:
   :show-inheritance:

ralph.git._worktree_lease
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git._worktree_lease
   :members:
   :show-inheritance:

ralph.git.commit_result
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.commit_result
   :members:
   :exclude-members: CommitCreationStatus

   :show-inheritance:

ralph.git.merge
~~~~~~~~~~~~~~~

.. automodule:: ralph.git.merge
   :members:
   :show-inheritance:

ralph.git.branch_relation
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.branch_relation
   :members:
   :show-inheritance:

ralph.git.listing_answers
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.listing_answers
   :members:
   :show-inheritance:

ralph.git.no_longer_ignored
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.no_longer_ignored
   :members:
   :show-inheritance:

ralph.git.merge_obstructions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.merge_obstructions
   :members:
   :show-inheritance:

ralph.git.rebase
~~~~~~~~~~~~~~~~

.. Note: ralph.git.rebase re-exports from its private submodules; using
   :no-members: avoids duplicate object-description warnings.

.. automodule:: ralph.git.rebase
   :no-members:

ralph.git.rebase.rebase
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.rebase
   :members:
   :show-inheritance:

ralph.git.rebase.rebase_checkpoint
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.rebase_checkpoint
   :members:
   :show-inheritance:

ralph.git.rebase.rebase_continuation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.rebase_continuation
   :members:
   :show-inheritance:

ralph.git.rebase.rebase_kinds
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.rebase_kinds
   :members:
   :show-inheritance:

ralph.git.rebase.rebase_preconditions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.rebase_preconditions
   :members:
   :show-inheritance:

ralph.git.rebase.rebase_state_machine
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.rebase_state_machine
   :members:
   :show-inheritance:

ralph.git.rebase.set_aside
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.set_aside
   :members:
   :show-inheritance:

ralph.git.rebase.half_started_rebase
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.half_started_rebase
   :members:
   :show-inheritance:

ralph.git.rebase.undo_half_started_rebase
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.undo_half_started_rebase
   :members:
   :show-inheritance:

ralph.git.secret_content
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.secret_content
   :members:
   :show-inheritance:

ralph.git.shared_config_guard
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.shared_config_guard
   :members:
   :show-inheritance:

ralph.git.changes_before_run
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.changes_before_run
   :members:
   :show-inheritance:

ralph.git.run_start_files
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.run_start_files
   :members:
   :show-inheritance:

ralph.git.subfolder_project
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.subfolder_project
   :members:
   :show-inheritance:

ralph.git.kept_versions
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.kept_versions
   :members:
   :show-inheritance:

ralph.git.live_git_process
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.live_git_process
   :members:
   :show-inheritance:

ralph.git.rebase.put_files_back
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.put_files_back
   :members:
   :show-inheritance:

ralph.git.rebase.unapplied_pick
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.unapplied_pick
   :members:
   :show-inheritance:

ralph.git.rebase.finished_rebase
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.finished_rebase
   :members:
   :show-inheritance:

ralph.git.rebase.commits_left_out
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.rebase.commits_left_out
   :members:
   :show-inheritance:

ralph.git.subprocess_runner
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.subprocess_runner
   :members:
   :show-inheritance:

ralph.git.remote_push
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.remote_push
   :members:
   :show-inheritance:

ralph.git.resolution_failure_cause
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.resolution_failure_cause
   :members:
   :show-inheritance:

ralph.git.lock_recovery
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.git.lock_recovery
   :members:
   :show-inheritance:

----

Workspace
---------

ralph.workspace
~~~~~~~~~~~~~~~

.. Note: ralph.workspace re-exports from its submodules; using :no-members: avoids
   duplicate object warnings from autodoc.

.. automodule:: ralph.workspace
   :no-members:

ralph.workspace.checkout_moves
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.workspace.checkout_moves
   :members:
   :show-inheritance:

ralph.workspace.context
~~~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.workspace.context exposes the workspace-context switch used by
   the auto-rebase conflict-resolution path. ``WorkspaceContext`` is the
   immutable bundle of the target's scope, config, policy, agent registry,
   effective MCP plan, and prompt path; ``workspace_context`` is the
   context manager that yields the bundle.

.. automodule:: ralph.workspace.context
   :members:
   :show-inheritance:

ralph.workspace.errors
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.workspace.errors
   :members:
   :show-inheritance:

ralph.workspace.fs
~~~~~~~~~~~~~~~~~~

.. Note: ralph.workspace.fs re-exports FsWorkspace which is already in ralph.workspace.__all__;
   using :no-members: avoids a duplicate object description warning for FsWorkspace.root when
   the package-level module and the submodule are both rendered by autodoc.

.. automodule:: ralph.workspace.fs
   :no-members:

ralph.workspace.memory
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.workspace.memory
   :members:
   :show-inheritance:

ralph.workspace.protocol
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.workspace.protocol
   :members:
   :show-inheritance:

ralph.workspace.scope
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.workspace.scope
   :members:
   :show-inheritance:

ralph.workspace.skip
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.workspace.skip
   :members:
   :show-inheritance:

ralph.mcp.server.snapshot_retention
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.server.snapshot_retention
   :members:
   :show-inheritance:

ralph.workspace.agent_dir_retention
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.workspace.agent_dir_retention
   :members:
   :show-inheritance:

ralph.workspace.awareness
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.workspace.awareness
   :members:
   :show-inheritance:

ralph.workspace.storage_lifecycle
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.workspace.storage_lifecycle
   :members:
   :show-inheritance:

----

Recovery
--------

ralph.recovery
~~~~~~~~~~~~~~

.. Note: ralph.recovery re-exports from its submodules; using :no-members: avoids
   duplicate cross-reference warnings.

.. automodule:: ralph.recovery
   :no-members:

ralph.recovery.attempt_facts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.attempt_facts
   :members:
   :show-inheritance:

ralph.recovery.attribution
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.attribution
   :members:
   :show-inheritance:

ralph.recovery.cooldown_end_text
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.cooldown_end_text
   :members:
   :show-inheritance:

ralph.recovery.typed_signal
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.typed_signal
   :members:
   :show-inheritance:

ralph.recovery.canary_marker_state
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.canary_marker_state
   :members:
   :show-inheritance:

ralph.recovery.canary_probe
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.canary_probe
   :members:
   :show-inheritance:

ralph.recovery.canary_probe_judge
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.canary_probe_judge
   :members:
   :show-inheritance:

ralph.recovery.canary_probe_launch
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.canary_probe_launch
   :members:
   :show-inheritance:

ralph.recovery.classifier
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.classifier
   :members:
   :show-inheritance:

ralph.recovery.connectivity
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.connectivity
   :members:
   :show-inheritance:

ralph.recovery.conflict_attempt_outcome
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.conflict_attempt_outcome
   :members:
   :show-inheritance:

ralph.recovery.controller
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.controller
   :members:
   :show-inheritance:

ralph.recovery.controller_factory
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.controller_factory
   :members:
   :show-inheritance:

ralph.recovery.cycle_cap
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.cycle_cap
   :members:
   :show-inheritance:

ralph.recovery.dead_agent_probe
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.dead_agent_probe
   :members:
   :show-inheritance:

ralph.recovery.dead_agent_verdict
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.dead_agent_verdict
   :members:
   :show-inheritance:

ralph.recovery.events
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.events
   :members:
   :show-inheritance:

ralph.recovery.storage_pressure
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.storage_pressure
   :members:
   :show-inheritance:

ralph.recovery.volume_shortfall
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.volume_shortfall
   :members:
   :show-inheritance:

ralph.recovery.testing
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.testing
   :members:
   :show-inheritance:

ralph.recovery.agent_selection
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.agent_selection
   :members:
   :show-inheritance:

ralph.recovery.classified_failure
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.classified_failure
   :members:
   :show-inheritance:

ralph.recovery.failure_category
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.failure_category
   :members:
   :show-inheritance:

ralph.recovery.failure_details
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.failure_details
   :members:
   :show-inheritance:

ralph.recovery.transport_failure_frames
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.transport_failure_frames
   :members:
   :show-inheritance:

ralph.recovery.probe_allowance
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.probe_allowance
   :members:
   :show-inheritance:

ralph.recovery.retry_prompt
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.retry_prompt
   :members:
   :show-inheritance:

ralph.recovery.agent_failure_ledger
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.agent_failure_ledger
   :members:
   :show-inheritance:

----

Runtime
-------

ralph.runtime
~~~~~~~~~~~~~

.. automodule:: ralph.runtime
   :members:
   :show-inheritance:

ralph.runtime.environment
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.runtime.environment
   :members:
   :show-inheritance:

ralph.runtime.verify_timeout
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.runtime.verify_timeout
   :no-members:

----

Process
-------

ralph.process
~~~~~~~~~~~~~

.. Note: ralph.process re-exports from its submodules; using :no-members: avoids
   duplicate object-description warnings.

.. automodule:: ralph.process
   :no-members:

ralph.process.child_liveness
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.child_liveness
   :members:
   :show-inheritance:

ralph.process.liveness
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.liveness
   :members:
   :show-inheritance:

ralph.process.lock_file
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.lock_file
   :members:
   :show-inheritance:

ralph.process.manager
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.manager
   :no-members:

ralph.process.manager.liveness_verifier
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.manager.liveness_verifier
   :members:
   :show-inheritance:

ralph.process.pty
~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.pty
   :members:
   :show-inheritance:

ralph.process.mcp_supervisor
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.mcp_supervisor
   :members:
   :show-inheritance:

ralph.process.monitor
~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.process.monitor re-exports from its submodules; using :no-members:
   avoids duplicate object-description warnings.

.. automodule:: ralph.process.monitor
   :no-members:

ralph.process.owner_stamp
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.owner_stamp
   :members:
   :show-inheritance:

ralph.process.parent_bound_pool
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.parent_bound_pool
   :members:
   :show-inheritance:

ralph.process.run_processes
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.run_processes
   :members:
   :show-inheritance:

ralph.process.teardown
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.teardown
   :members:
   :show-inheritance:

ralph.process.session_orphan_reaper
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.session_orphan_reaper
   :members:
   :show-inheritance:

ralph.process.killable_process_like
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.killable_process_like
   :members:
   :show-inheritance:

ralph.process.unmanaged_terminate
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.unmanaged_terminate
   :members:
   :show-inheritance:

API
---

ralph.api
~~~~~~~~~

.. automodule:: ralph.api
   :no-members:

ralph.api.opencode
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.api.opencode
   :members:
   :show-inheritance:

ralph.supervising
~~~~~~~~~~~~~~~~~

.. automodule:: ralph.supervising
   :members:
   :show-inheritance:

Utilities
---------

ralph.checkpoint
~~~~~~~~~~~~~~~~

.. automodule:: ralph.checkpoint
   :no-members:

ralph.checkpoint.builder
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.checkpoint.builder
   :members:
   :show-inheritance:

ralph.checkpoint.execution_history
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.checkpoint.execution_history
   :members:
   :show-inheritance:

ralph.checkpoint.run_context
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.checkpoint.run_context
   :members:
   :show-inheritance:

ralph.checkpoint.size_monitor
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.checkpoint.size_monitor
   :members:
   :show-inheritance:

ralph.checkpoint.checkpoint_payload
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.checkpoint.checkpoint_payload
   :members:
   :show-inheritance:

ralph.checkpoint.execution_step
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.checkpoint.execution_step
   :members:
   :show-inheritance:

ralph.checkpoint.size_alert
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.checkpoint.size_alert
   :members:
   :show-inheritance:

ralph.checkpoint.size_check_result
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.checkpoint.size_check_result
   :members:
   :show-inheritance:

ralph.checkpoint.size_thresholds
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.checkpoint.size_thresholds
   :members:
   :show-inheritance:

ralph.checkpoint.step_outcome
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.checkpoint.step_outcome
   :members:
   :show-inheritance:

ralph.diagnostics
~~~~~~~~~~~~~~~~~

.. automodule:: ralph.diagnostics
   :members:
   :show-inheritance:

ralph.diagnostics.fs_health
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.diagnostics.fs_health
   :members:
   :show-inheritance:

ralph.diagnostics.workspace_health
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.diagnostics.workspace_health
   :members:
   :show-inheritance:

ralph.diagnostics.host_pressure
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.diagnostics.host_pressure
   :members:
   :show-inheritance:

ralph.diagnostics.heap_census
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.diagnostics.heap_census
   :members:
   :show-inheritance:

ralph.display
~~~~~~~~~~~~~

.. automodule:: ralph.display
   :members:
   :show-inheritance:
   :exclude-members: DisplayContext, make_display_context

ralph.display.activity_model
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.activity_model
   :members:
   :show-inheritance:

ralph.display.activity_event_kind
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.activity_event_kind
   :members:
   :show-inheritance:

ralph.display.activity_provider
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.activity_provider
   :members:
   :show-inheritance:

ralph.display.activity_visibility_hint
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.activity_visibility_hint
   :members:
   :show-inheritance:

ralph.display.activity_router
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.activity_router
   :members:
   :show-inheritance:

ralph.display.agent_event_renderer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.agent_event_renderer
   :members:
   :show-inheritance:

ralph.display.artifact_reader
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.artifact_reader
   :members:
   :show-inheritance:

ralph.display.auto_integrate_message
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.auto_integrate_message

ralph.display.integration_display_label
---------------------------------------

.. automodule:: ralph.display.integration_display_label
   :members:
   :show-inheritance:

ralph.display.capability_observation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.capability_observation
   :members:
   :show-inheritance:

ralph.display.capability_observation_recorder
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.capability_observation_recorder
   :members:
   :show-inheritance:

ralph.display.context
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.context
   :members:
   :show-inheritance:

ralph.display.completion_summary
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.completion_summary
   :members:
   :show-inheritance:

ralph.display.content_condenser
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.content_condenser
   :members:
   :show-inheritance:

ralph.display.edit_preview
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.edit_preview
   :members:
   :show-inheritance:

ralph.display.preview_payload
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.preview_payload
   :members:
   :show-inheritance:

ralph.display.scene_catalog
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.scene_catalog
   :members:
   :show-inheritance:

ralph.display.language_inference
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.language_inference
   :members:
   :show-inheritance:

ralph.display.lifecycle_filter
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.lifecycle_filter
   :members:
   :show-inheritance:

ralph.display.line_sanitizer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.line_sanitizer
   :members:
   :show-inheritance:

ralph.display.log_sink
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.log_sink
   :members:
   :show-inheritance:

ralph.display.vt_normalizer
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.vt_normalizer
   :members:
   :show-inheritance:

ralph.display.long_content_summary
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.long_content_summary
   :members:
   :show-inheritance:

ralph.display.terminal_restore
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.terminal_restore
   :members:
   :show-inheritance:

ralph.display.excepthook
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.excepthook
   :members:
   :show-inheritance:

ralph.display.fault_log
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.fault_log
   :members:
   :show-inheritance:

ralph.display.mode
~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.mode
   :members:
   :show-inheritance:

ralph.display.parallel_display
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.parallel_display
   :members:
   :show-inheritance:

ralph.display.phase_lifecycle
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.phase_lifecycle
   :members:
   :show-inheritance:

ralph.display.phase_status
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.phase_status
   :members:
   :show-inheritance:

ralph.display.prompt_reader
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.prompt_reader
   :members:
   :show-inheritance:

ralph.display.presented_entry
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.presented_entry
   :members:
   :show-inheritance:

ralph.display.raw_log_breaks
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.raw_log_breaks
   :members:
   :show-inheritance:

ralph.display.raw_overflow
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.raw_overflow
   :members:
   :show-inheritance:

ralph.display.record_writer
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.record_writer
   :members:
   :show-inheritance:

ralph.display.ring_buffer
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.ring_buffer
   :members:
   :show-inheritance:

ralph.display.snapshot
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.snapshot
   :members:
   :show-inheritance:

ralph.display.status_bar
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.status_bar
   :members:
   :show-inheritance:

ralph.display.subscriber
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.subscriber
   :members:
   :show-inheritance:

ralph.display.syntax_theme
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.syntax_theme
   :members:
   :show-inheritance:

ralph.display.theme
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.theme
   :members:
   :show-inheritance:

ralph.display.tool_args
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.display.tool_args
   :members:
   :show-inheritance:

ralph.executor
~~~~~~~~~~~~~~

.. Note: ralph.executor re-exports from its submodules; using :no-members: avoids
   duplicate object-description warnings.

.. automodule:: ralph.executor
   :no-members:

ralph.executor.process
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.executor.process
   :members:
   :show-inheritance:

ralph.exit_pause
~~~~~~~~~~~~~~~~

.. automodule:: ralph.exit_pause
   :members:
   :show-inheritance:

ralph.interrupt
~~~~~~~~~~~~~~~

.. Note: ralph.interrupt re-exports its submodules; using :no-members: avoids
   duplicate object-description warnings while keeping the package documented.

.. automodule:: ralph.interrupt
   :no-members:

ralph.interrupt.asyncio_bridge
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.interrupt.asyncio_bridge
   :members:
   :show-inheritance:

ralph.interrupt.controller
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.interrupt.controller
   :members:
   :show-inheritance:

ralph.interrupt.dispatcher
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.interrupt.dispatcher
   :members:
   :show-inheritance:

ralph.interrupt.state
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.interrupt.state
   :members:
   :show-inheritance:

ralph.interrupt.signal_getter
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.interrupt.signal_getter
   :members:
   :show-inheritance:

ralph.interrupt.signal_handler
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.interrupt.signal_handler
   :members:
   :show-inheritance:

ralph.interrupt.signal_setter
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.interrupt.signal_setter
   :members:
   :show-inheritance:

ralph.files
~~~~~~~~~~~

.. Note: ralph.files re-exports from its submodules; using :no-members: avoids
   duplicate object-description warnings.

.. automodule:: ralph.files
   :no-members:

ralph.files.operations
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.files.operations
   :members:
   :show-inheritance:

ralph.guidelines
~~~~~~~~~~~~~~~~

.. automodule:: ralph.guidelines
   :members:
   :show-inheritance:

ralph.guidelines.go
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.guidelines.go
   :members:
   :show-inheritance:

ralph.guidelines.java
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.guidelines.java
   :members:
   :show-inheritance:

ralph.guidelines.javascript
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.guidelines.javascript
   :members:
   :show-inheritance:

ralph.guidelines.php
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.guidelines.php
   :members:
   :show-inheritance:

ralph.guidelines.python
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.guidelines.python
   :members:
   :show-inheritance:

ralph.guidelines.ruby
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.guidelines.ruby
   :members:
   :show-inheritance:

ralph.guidelines.rust
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.guidelines.rust
   :members:
   :show-inheritance:

ralph.guidelines.stack
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.guidelines.stack
   :members:
   :show-inheritance:

ralph.language_detector
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.language_detector
   :members:
   :show-inheritance:

ralph.language_detector.extensions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.language_detector.extensions
   :members:
   :show-inheritance:

ralph.language_detector.models
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.language_detector.models
   :members:
   :show-inheritance:

ralph.language_detector.project_files
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.language_detector.project_files
   :members:
   :show-inheritance:

ralph.language_detector.scanner
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.language_detector.scanner
   :members:
   :show-inheritance:

ralph.language_detector.signatures
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.language_detector.signatures
   :members:
   :show-inheritance:

----

Project Policy
--------------

This group owns the project-policy-readiness preflight: the versioned,
machine-checkable schema (markers, required headings, RALPH-FACT /
RALPH-COMMAND / RALPH-LANG / RALPH-INAPPLICABLE field markers), the
shared readiness-evidence inventory the validator and the cache share,
the deterministic validator, the change-aware READY cache, the AGENTS.md
/ CLAUDE.md idempotent bootstrap, the bundled starter policies, the
deterministic preflight orchestrator, and the synchronous, bounded,
out-of-graph remediation driver.

ralph.project_policy
~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.project_policy re-exports the public preflight API and the
   submodules; using :no-members: avoids duplicate cross-reference warnings.

.. automodule:: ralph.project_policy
   :no-members:

ralph.project_policy.check
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.check
   :members:
   :show-inheritance:

ralph.project_policy.guard_inventory
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.guard_inventory
   :members:
   :show-inheritance:

ralph.project_policy.markers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.markers
   :members:
   :show-inheritance:

ralph.project_policy.schema_state
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.schema_state
   :members:
   :show-inheritance:

ralph.project_policy.models
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.models
   :members:
   :show-inheritance:

ralph.project_policy.evidence
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.evidence
   :members:
   :show-inheritance:

ralph.project_policy.agents_md
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.agents_md
   :members:
   :show-inheritance:

ralph.project_policy.validators
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.validators
   :members:
   :show-inheritance:

ralph.project_policy.instruction_surface
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.instruction_surface
   :members:
   :show-inheritance:

ralph.project_policy.capture_probe
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.capture_probe
   :members:
   :show-inheritance:

ralph.project_policy.capture_failure_record
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.capture_failure_record
   :members:
   :show-inheritance:

ralph.project_policy.cache
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.cache
   :members:
   :show-inheritance:

ralph.project_policy.preflight
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.preflight
   :members:
   :show-inheritance:

ralph.project_policy.readiness_catchup
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.readiness_catchup
   :members:
   :show-inheritance:

ralph.project_policy.guard_downgrades
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.guard_downgrades
   :members:
   :show-inheritance:

ralph.project_policy.run_timestamps
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.run_timestamps
   :members:
   :show-inheritance:

ralph.project_policy.remediation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.remediation
   :members:
   :show-inheritance:

ralph.project_policy.publication
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.publication
   :members:
   :show-inheritance:

ralph.project_policy.guard_coverage
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.guard_coverage
   :members:
   :show-inheritance:

ralph.project_policy.guard_rows
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.guard_rows
   :members:
   :show-inheritance:

ralph.project_policy.starter_requirements
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.starter_requirements
   :members:
   :show-inheritance:

ralph.project_policy.round_recorder
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.round_recorder
   :members:
   :show-inheritance:

ralph.project_policy.round_landing
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.round_landing
   :members:
   :show-inheritance:

ralph.project_policy.finalization
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.finalization
   :members:
   :show-inheritance:

ralph.project_policy.analysis
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.analysis
   :members:
   :show-inheritance:

ralph.project_policy.analysis_decision
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.analysis_decision
   :members:
   :show-inheritance:

ralph.project_policy.pipeline_capture
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.pipeline_capture
   :members:
   :show-inheritance:

ralph.project_policy.pipeline_route
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.pipeline_route
   :members:
   :show-inheritance:

ralph.project_policy.pipeline_phase
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.pipeline_phase
   :members:
   :show-inheritance:

ralph.project_policy.pipeline_graph
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.pipeline_graph
   :members:
   :show-inheritance:

ralph.project_policy.pipeline_driver
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.pipeline_driver
   :members:
   :show-inheritance:

ralph.project_policy.policy_mode
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.policy_mode
   :members:
   :show-inheritance:

ralph.project_policy.reset
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.reset
   :members:
   :show-inheritance:

ralph.project_policy.cli_integration
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.cli_integration
   :members:
   :show-inheritance:

ralph.project_policy.status_bar
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.status_bar
   :members:
   :show-inheritance:

ralph.project_policy.starters
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. Note: ralph.project_policy.starters exposes the bundled starter-policy
   bundle; using :no-members: avoids duplicate cross-reference warnings
   because the bundled markdown content is data, not Python API surface.

.. automodule:: ralph.project_policy.starters
   :no-members:

----

Prompts
-------

ralph.prompts
~~~~~~~~~~~~~

.. automodule:: ralph.prompts
   :members:
   :show-inheritance:

ralph.prompts.commit
~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.commit
   :members:
   :show-inheritance:

ralph.prompts.debug_dump
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.debug_dump
   :members:
   :show-inheritance:

ralph.prompts.developer
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.developer
   :members:
   :show-inheritance:

ralph.prompts.materialize
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.materialize
   :members:
   :show-inheritance:

ralph.prompts.materialize_support
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.materialize_support
   :members:
   :show-inheritance:

ralph.prompts.last_cycle
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.last_cycle
   :members:
   :show-inheritance:

ralph.prompts.partial_development_result
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.partial_development_result
   :members:
   :show-inheritance:

ralph.prompts.payload_refs
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.payload_refs
   :members:
   :show-inheritance:

ralph.prompts.master_prompt
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.master_prompt
   :members:
   :show-inheritance:

ralph.prompts.prompt_digest
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.prompt_digest
   :members:
   :show-inheritance:

ralph.prompts.template_context
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.template_context
   :members:
   :show-inheritance:

ralph.prompts.template_engine
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.template_engine
   :members:
   :show-inheritance:

ralph.prompts.template_rendering_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.template_rendering_error
   :members:
   :show-inheritance:

ralph.prompts.template_registry
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.template_registry
   :members:
   :show-inheritance:

ralph.prompts.template_variables
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.template_variables
   :no-members:

ralph.prompts.types
~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.types
   :members:
   :show-inheritance:

ralph.prompts.unfinished_work
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.unfinished_work
   :members:
   :show-inheritance:
   :exclude-members: CapabilitySet,PolicyFlag,PolicyFlagSet

Testing
-------

.. Note: Every public package under ralph/ must have an autodoc entry here.
   When adding a new package, add the corresponding ~~~ section.

ralph.testing
~~~~~~~~~~~~~

.. Note: ralph.testing re-exports timeout helpers from ralph.verify_timeout;
   using :no-members: avoids duplicate cross-reference warnings.

.. automodule:: ralph.testing
   :no-members:

ralph.testing.fake_agent_executor
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.fake_agent_executor
   :members:
   :show-inheritance:

ralph.testing.pytest_shard_report_plugin
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.pytest_shard_report_plugin
   :members:
   :show-inheritance:

ralph.testing.shard_weights
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.shard_weights
   :members:
   :show-inheritance:

ralph.testing.pytest_timeout_plugin
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.pytest_timeout_plugin
   :members:
   :show-inheritance:

ralph.testing.pytest_shard_manifest_plugin
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.pytest_shard_manifest_plugin
   :members:
   :show-inheritance:

ralph.testing.audit_artifact_submission_canonical_path
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_artifact_submission_canonical_path
   :members:
   :show-inheritance:

ralph.testing.audit_di_seam
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_di_seam
   :members:
   :show-inheritance:

ralph.testing.audit_cast_policy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_cast_policy
   :members:
   :show-inheritance:

ralph.testing.audit_kwargs_forwarding
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_kwargs_forwarding
   :members:
   :show-inheritance:

ralph.testing.audit_opts_key_drift
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_opts_key_drift
   :members:
   :show-inheritance:

ralph.testing.audit_import_order
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_import_order
   :members:
   :show-inheritance:

ralph.testing.audit_fenced_artifact_examples
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_fenced_artifact_examples
   :members:
   :show-inheritance:

ralph.testing.audit_filesystem_read_consolidation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_filesystem_read_consolidation
   :members:
   :show-inheritance:

ralph.testing.audit_filesystem_write_consolidation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_filesystem_write_consolidation
   :members:
   :show-inheritance:

ralph.testing.audit_parallelization_dormant
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_parallelization_dormant
   :members:
   :show-inheritance:

ralph.testing.audit_resource_lifecycle
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_resource_lifecycle
   :members:
   :show-inheritance:

ralph.testing.audit_mcp_agent_boundary
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_mcp_agent_boundary
   :no-members:

ralph.testing.audit_prompt_single_sourcing
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_prompt_single_sourcing
   :members:
   :show-inheritance:

ralph.testing.audit_template_render_integrity
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_template_render_integrity
   :members:
   :show-inheritance:

ralph.testing.audit_terminal_escape_containment
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_terminal_escape_containment
   :members:
   :show-inheritance:

ralph.testing.audit_watchdog_drift
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_watchdog_drift
   :members:
   :show-inheritance:

ralph.testing.audit_workspace_resource_inventory
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_workspace_resource_inventory
   :members:
   :show-inheritance:

ralph.testing.audit_cooldown_only
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_cooldown_only
   :members:
   :show-inheritance:

ralph.testing.audit_agent_failure_single_owner
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_agent_failure_single_owner
   :members:
   :show-inheritance:

ralph.testing.audit_comments
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_comments
   :members:
   :show-inheritance:

ralph.testing.audit_dependency_integrity
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_dependency_integrity
   :members:
   :show-inheritance:

ralph.testing.audit_instruction_integrity
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_instruction_integrity
   :members:
   :show-inheritance:

ralph.testing.audit_secret_scan
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_secret_scan
   :members:
   :show-inheritance:

ralph.testing.audit_sast
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_sast
   :members:
   :show-inheritance:

ralph.testing.audit_project_policy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_project_policy
   :members:
   :show-inheritance:

ralph.testing.audit_test_integrity
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_test_integrity
   :members:
   :show-inheritance:

ralph.telemetry
~~~~~~~~~~~~~~~

.. automodule:: ralph.telemetry
   :no-members:

----

Integrations
------------

This group is the engine-side half of the Ralph-Workflow-Pro contract.
It exposes the package and its public API for sphinx cross-references,
the workspace and prompt hooks, the heartbeat / watcher / marker
helpers, and the state-query surface used by an attached Pro Support
session. The detailed contract lives at :doc:`pro-support`; this entry
keeps the module surface discoverable so contributors can land
changes against the Pro Support boundary without reading the full
contract page.

ralph.pro_support
~~~~~~~~~~~~~~~~~

.. Note: ralph.pro_support is the engine-side half of the Ralph-Workflow-Pro
   contract. The detailed contract page is :doc:`pro-support`; this entry
   exposes the package and its public API for sphinx cross-references.

.. automodule:: ralph.pro_support
   :no-members:

ralph.pro_support.env
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pro_support.env
   :members:
   :show-inheritance:

ralph.pro_support.workspace
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pro_support.workspace
   :members:
   :show-inheritance:

ralph.pro_support.prompt
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pro_support.prompt
   :members:
   :show-inheritance:

ralph.pro_support.marker
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pro_support.marker
   :members:
   :show-inheritance:

ralph.pro_support.heartbeat
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pro_support.heartbeat
   :members:
   :show-inheritance:

ralph.pro_support.watcher
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pro_support.watcher
   :members:
   :show-inheritance:

ralph.pro_support.hooks
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pro_support.hooks
   :members:
   :show-inheritance:

ralph.pro_support.state_query
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pro_support.state_query
   :members:
   :show-inheritance:

----

Verification Audits
-------------------

These static verification audits protect repository-wide contributor
contracts. They are invoked by ``make verify`` and expose their diagnostics as
Python modules for maintainers who need to run a focused audit locally.

ralph.testing.verification_prompt_evaluation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.verification_prompt_evaluation
   :members:
   :show-inheritance:


ralph.visual
~~~~~~~~~~~~

.. automodule:: ralph.visual
   :members:
   :show-inheritance:

ralph.visual.before_set
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.before_set
   :members:
   :show-inheritance:

ralph.visual.capture_cell
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.capture_cell
   :members:
   :show-inheritance:

ralph.visual.capture_lifecycle
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.capture_lifecycle
   :members:
   :show-inheritance:

ralph.visual.capture_request
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.capture_request
   :members:
   :show-inheritance:

ralph.visual.capture_set
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.capture_set
   :members:
   :show-inheritance:

ralph.visual.design_verdict
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.design_verdict
   :members:
   :show-inheritance:

ralph.visual.development_start
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.development_start
   :members:
   :show-inheritance:

ralph.visual.judgement_tier
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.judgement_tier
   :members:
   :show-inheritance:

ralph.visual.on_demand_capture_evidence
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.on_demand_capture_evidence
   :members:
   :show-inheritance:

ralph.visual.on_demand_judgement_deps
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.on_demand_judgement_deps
   :members:
   :show-inheritance:

ralph.visual.on_demand_judgement_result
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.on_demand_judgement_result
   :members:
   :show-inheritance:

ralph.visual.policy_facts
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.policy_facts
   :members:
   :show-inheritance:

ralph.visual.visual_finding
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.visual.visual_finding
   :members:
   :show-inheritance:

ralph.agents.delegation_capabilities
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.delegation_capabilities
   :members:
   :show-inheritance:

ralph.agents.multimodal_status
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.multimodal_status
   :members:
   :show-inheritance:

ralph.agents.vision_agent_provisioning
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.vision_agent_provisioning
   :members:
   :show-inheritance:

ralph.mcp.artifacts.design_verdict
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.design_verdict
   :members:
   :show-inheritance:

ralph.mcp.artifacts.markdown.specs.design_verdict
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.artifacts.markdown.specs.design_verdict
   :members:
   :show-inheritance:

ralph.mcp._model_flag_parser
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp._model_flag_parser
   :members:
   :show-inheritance:

ralph.project_policy.portfolio
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.project_policy.portfolio
   :members:
   :show-inheritance:


ralph.prompts.commit_evidence
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.prompts.commit_evidence
   :members:
   :show-inheritance:

ralph.mcp.tools.commit_normalization
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.mcp.tools.commit_normalization
   :members:
   :show-inheritance:

ralph.agents.invoke.termination_recorder
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.agents.invoke.termination_recorder
   :members:
   :show-inheritance:

ralph.pipeline.agent_entry_point
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.agent_entry_point
   :members:
   :show-inheritance:

ralph.pipeline.attempt_finalizer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.attempt_finalizer
   :members:
   :show-inheritance:

ralph.pipeline.attempt_result
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.attempt_result
   :members:
   :show-inheritance:

ralph.pipeline.attempt_runner
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.attempt_runner
   :members:
   :show-inheritance:

ralph.pipeline.attempt_runner_deps
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.attempt_runner_deps
   :members:
   :show-inheritance:

ralph.process.manager.process_termination_issuer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.process.manager.process_termination_issuer
   :members:
   :show-inheritance:

ralph.recovery.agent_config_fingerprint
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.agent_config_fingerprint
   :members:
   :show-inheritance:

ralph.recovery.attempt_failure_log_line
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.attempt_failure_log_line
   :members:
   :show-inheritance:

ralph.recovery.attempt_outcome
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.attempt_outcome
   :members:
   :show-inheritance:

ralph.recovery.attempt_outcome_kind
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.attempt_outcome_kind
   :members:
   :show-inheritance:

ralph.recovery.end_attempt
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.end_attempt
   :members:
   :show-inheritance:

ralph.recovery.false_cooldown_feedback
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.false_cooldown_feedback
   :members:
   :show-inheritance:

ralph.recovery.false_cooldown_fixture
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.false_cooldown_fixture
   :members:
   :show-inheritance:

ralph.recovery.termination_log_entry
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.termination_log_entry
   :members:
   :show-inheritance:

ralph.testing.repo_structure_boundary_b12
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.repo_structure_boundary_b12
   :members:
   :show-inheritance:

ralph.testing.repo_structure_boundary_rules
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.repo_structure_boundary_rules
   :members:
   :show-inheritance:

ralph.testing.repo_structure_git_plumbing
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.repo_structure_git_plumbing
   :members:
   :show-inheritance:

ralph.pipeline.key_unavailable
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.key_unavailable
   :members:
   :show-inheritance:

ralph.pipeline.ladder_effect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.ladder_effect
   :members:
   :show-inheritance:

ralph.pipeline.ladder_effect_kind
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.ladder_effect_kind
   :members:
   :show-inheritance:

ralph.pipeline.ladder_facts
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.ladder_facts
   :members:
   :show-inheritance:

ralph.pipeline.ladder_state
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.ladder_state
   :members:
   :show-inheritance:

ralph.pipeline.ladder_step_result
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.ladder_step_result
   :members:
   :show-inheritance:

ralph.pipeline.ladder_transition
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.ladder_transition
   :members:
   :show-inheritance:

ralph.pipeline.gate_ending
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.gate_ending
   :members:
   :show-inheritance:

ralph.pipeline.run_ending
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.run_ending
   :members:
   :show-inheritance:

ralph.pipeline.unneeded_analysis
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.unneeded_analysis
   :members:
   :show-inheritance:

ralph.pipeline.landed_commit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.landed_commit
   :members:
   :show-inheritance:

ralph.pipeline.landed_verdict
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.landed_verdict
   :members:
   :show-inheritance:

ralph.pipeline.last_resort_agent_pool
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.last_resort_agent_pool
   :members:
   :show-inheritance:

ralph.pipeline.last_resort_agent_proof
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.last_resort_agent_proof
   :members:
   :show-inheritance:

ralph.pipeline.last_resort_wait_proof
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.last_resort_wait_proof
   :members:
   :show-inheritance:

ralph.pipeline.resolution_attempt_key
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.resolution_attempt_key
   :members:
   :show-inheritance:

ralph.pipeline.resolution_gate_decision
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.resolution_gate_decision
   :members:
   :show-inheritance:

ralph.pipeline.resolution_gate_facts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.resolution_gate_facts
   :members:
   :show-inheritance:

ralph.pipeline.resolution_outcome_config_failure
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.resolution_outcome_config_failure
   :members:
   :show-inheritance:

ralph.pipeline.resolution_outcome_cooling_down
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.resolution_outcome_cooling_down
   :members:
   :show-inheritance:

ralph.pipeline.resolution_outcome_producer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.resolution_outcome_producer
   :members:
   :show-inheritance:

ralph.pipeline.resolution_outcome_resolved
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.resolution_outcome_resolved
   :members:
   :show-inheritance:

ralph.pipeline.resolution_outcome_retry_later
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.resolution_outcome_retry_later
   :members:
   :show-inheritance:

ralph.pipeline.resolution_outcome_type
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.resolution_outcome_type
   :members:
   :show-inheritance:

ralph.pipeline.status_bar_authority
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.status_bar_authority
   :members:
   :show-inheritance:

ralph.pipeline.status_bar_operation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.status_bar_operation
   :members:
   :show-inheritance:

ralph.pipeline.stop_resolution_blocked
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.stop_resolution_blocked
   :members:
   :show-inheritance:

ralph.pipeline.stop_resolution_trigger
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.stop_resolution_trigger
   :members:
   :show-inheritance:

ralph.pipeline.terminal_state_violation_error
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.pipeline.terminal_state_violation_error
   :members:
   :show-inheritance:

ralph.recovery.eligibility_wait
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.eligibility_wait
   :members:
   :show-inheritance:

ralph.recovery.wait_kind
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.recovery.wait_kind
   :members:
   :show-inheritance:

ralph.testing.audit_integration_invariants
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_integration_invariants
   :members:
   :show-inheritance:

ralph.testing.audit_integration_agent_path
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_integration_agent_path
   :members:
   :show-inheritance:

ralph.testing.audit_agent_attempt_path
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_agent_attempt_path
   :members:
   :show-inheritance:

ralph.testing.audit_banned_constructs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: ralph.testing.audit_banned_constructs
   :members:
   :show-inheritance:
