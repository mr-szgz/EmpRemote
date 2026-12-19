# README

Never create, edit, replace, or delete README.md unless the user explicitly requests that change. This rule also applies during releases and documentation updates.
Never write prose or explanations in README.md.

# Issue tracking

We use Linear to track issues.

# GitHub identity

Use only `mr-szgz` for EmpRemote. Before GitHub access, run `gh auth switch --hostname github.com --user mr-szgz` and verify `gh api user --jq .login` returns `mr-szgz`. Use the verified GitHub CLI credentials for Git network operations.

Before committing or tagging, check `git var GIT_AUTHOR_IDENT` and `git var GIT_COMMITTER_IDENT` in the actual checkout, including any release clone. Both must use `mr-szgz` and its GitHub noreply address. Set these with repository-local Git configuration.
