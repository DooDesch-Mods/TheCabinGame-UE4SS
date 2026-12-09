# Distribution publishing

## Selected package

`distribution.json` records the exact upstream basic asset, full source commit,
SHA-256, size and license hash. The builder downloads that asset and checks its
bytes, archive paths, required loader files and preserved upstream license.
The output ZIP is the original asset, not a repackaged loader.

Upstream `experimental-latest` is a rolling release: every new build replaces its
assets, so its download URLs break. Older builds stay in the `experimental` archive
release, and the selected `url` points there. If the URL returns 404, `prepare`
looks the asset up by name and SHA-256 in both releases and logs the URL it found.

Use Python 3.13. `python tools/distribution.py prepare` creates the package and
receipt under `dist`. Use `--source <original.zip>` to check a local copy.
`python -m unittest discover -s tests` runs the offline guards.

## Update flow

1. **New stable UE4SS release.** The daily **Propose UE4SS updates** workflow reads
   upstream's latest stable release. When it is newer than `distribution.json`, it
   checks the asset's SHA-256, archive paths and loader files, rewrites every manifest
   field together and opens the pull request `feat(distribution): select UE4SS <version>`.
   The ZIP is kept as the run's `ue4ss-upstream-candidate` artifact. A pull request that
   was closed unmerged is not proposed again. If upstream omits a digest, the job fails
   instead of treating the asset as verified.
2. **In-game test.** Test game startup, the Cabin mods, one round of gameplay, loader logs
   and Vortex install and purge with the candidate ZIP. Then add the acceptance block to
   `distribution.json` on the pull request branch:
   `"acceptance": {"sha256": "<package SHA-256>", "gameBuild": "<game build>", "evidence": "<what passed>"}`.
   CI checks do not replace this test.
3. **Merge.** The push to `main` changes the version in `distribution.json`, and the
   **Release and update Nexus** workflow publishes it: the tag and GitHub release with the
   original ZIP and its receipt, the Nexus file and the Discord announcement. Without a
   matching acceptance block the run fails before anything is published.

A manual run of **Release and update Nexus** retries an existing version. **publish_nexus**
defaults to false; check the Nexus file versions before a retry with it.

| Setting | Purpose |
|---|---|
| Variable `NEXUS_FILE_GROUP_ID` | API File ID of this loader page's Main File |
| Variable `NEXUS_MOD_ID` | API Unique Mod ID for this loader page's Changelogs tab |
| Secret `NEXUSMODS_API_KEY` | Existing organizational Nexus key |

The loader has its own page and IDs. Do not reuse the Vortex extension or
ChairMarker file-group ID. Manual import of the original basic ZIP passed in
Vortex 2.8.0 with extension 0.1.1, including gameplay and purge. Mod Manager
Download stays off until the approved game mapping and download routing are checked.

The official Nexus action is pinned to
`c96019556046053aa26044b44396cd38929daf23`. Successful uploads must return a version
ID. Inspect the actual Nexus file versions before retrying a failed/timed-out
upload; it may already have created a version before a later operation failed.
