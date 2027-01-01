# Open decisions

These questions are for the maintainer. Do not change the behavior they describe until the maintainer has answered, and do not work around it. [The status guide](README.md) says what else is open.

| Question | Current behavior |
|---|---|
| Should one repository be able to hold several Ralph Workflow projects? | A start in a subfolder with its own configuration is refused. |
| Should Ralph Workflow rebase and push commits that a person made on the local target branch? | It does. With remote sync on, the local target follows the remote, as the [configuration reference](../../ralph-workflow/docs/sphinx/configuration.md) describes. |
| May a project built on the starter policy inherit from library classes, such as data models? | The starter clean-code policy bans Python inheritance across modules. |
| Should the search index and its tools `ralph_graph`, `ralph_reindex` and `ralph_index_status` stay? | They are part of the tool surface. |
