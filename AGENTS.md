# Repository Guidelines

## Project Structure

The only project file tracked before this guide was `README.md`, which contains the project name, `dakmails`. Keep the project overview and setup instructions in that file. Use this guide for contributor workflows.

When adding the first implementation, follow the chosen framework’s directory conventions. If it leaves layout open, use `src/` for application code, `tests/` for automated tests, and `assets/` for static files. Document the actual layout here when those directories exist.

## Local Development and Checks

The repository has no configured build, local server, or test runner. Run these checks from the repository root before submitting changes.

- `git status --short` lists changed and untracked files.
- `git diff --check` checks unstaged changes for whitespace errors and conflict markers.
- `git diff --cached --check` checks staged changes before committing.

When introducing tooling, record prerequisites and exact install, run, build, and test commands in `README.md`. Verify them from a clean checkout.

## Style and Testing

Use a single top-level Markdown heading per document, descriptive section headings, and backticks around commands and paths. Preview changed Markdown and check relative links.

No formatter, linter, test framework, or coverage threshold is configured. With the first code contribution, document indentation and naming conventions and include a test for the new behavior. Choose test filenames that the runner discovers automatically.

## Commits and Pull Requests

The sole existing commit, `Create README.md`, uses a short imperative subject. Follow that pattern with focused messages such as `Document local setup`.

In each pull request, explain the change and its purpose, link any related issue, and list the checks you ran. Include screenshots for visible interface changes.
