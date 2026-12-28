# Contribution City setup

The city is generated from the GitHub GraphQL contribution calendar by `scripts/generate_contribution_city.py`.

## First run

1. Push this branch to your profile repository.
2. In **Settings → Actions → General → Workflow permissions**, select **Read and write permissions**. The workflow also declares `permissions: contents: write`.
3. Open **Actions → Update contribution city → Run workflow** and run it on this branch.
4. The workflow replaces the included sample preview at `assets/contribution-city.svg` with the current 365-day contribution calendar and commits the generated SVG.

The included SVG is a visual preview generated with deterministic demo data so the zoomed-in isometric voxel snake is visible immediately. The palette uses forest greens, warm earth-browns, muted sage and brushed-silver highlights. Its displayed contribution totals are not real. The first successful workflow run replaces it with live data.

## Optional private contribution counts

The workflow uses the built-in `GITHUB_TOKEN` by default. To request private contribution counts where GitHub permits them, create a token with `read:user` access and add it as an Actions secret named `GH_CONTRIBUTIONS_TOKEN`. The built-in `GITHUB_TOKEN` is still used to commit the generated SVG.

If the profile repository owner is not the account whose contributions should be shown, add a repository variable named `CONTRIBUTION_USERNAME` with the target GitHub login.

## Refresh schedule

The workflow runs daily at 04:23 UTC and can also be started manually. GitHub may delay scheduled runs, and scheduled workflows run only from the repository's default branch. Manual runs can be started from this feature branch.

## Local preview

```bash
python3 scripts/generate_contribution_city.py --username codeprabhu --demo --output /tmp/contribution-city-demo.svg
```

The `--demo` flag is only for local preview and is never used by the Actions workflow.
