# S6000 LineageOS 15.1 dependency recovery

Recover missing AOSP dependencies for the Lenovo S6000-H Oreo port. The workflow fetches the exact upstream `android-8.1.0_r52` tag into shallow bare Git repositories, checks connectivity, splits each pack into parts of at most 900 MiB, and uploads them with SHA-256 indices to a per-run prerelease. Each job handles one dependency, with at most four concurrent jobs. No device dumps, user data or proprietary Lenovo blobs are uploaded.

## 1. Find missing projects on the Mac

Stop any current repo sync first. From the existing checkout:

```sh
export PATH="$HOME/S6000/tools:$PATH"
cd /Volumes/S6000ROM
curl -fL https://raw.githubusercontent.com/mohamadiank/romdownload/main/scripts/recover.py -o "$HOME/S6000/tools/recover-oreo.py"
python3 "$HOME/S6000/tools/recover-oreo.py" plan
```

Copy the JSON array on stdout. If empty, no missing r52 AOSP refs were detected. Non-AOSP LineageOS repositories are not included; use normal repo sync for those. If over 256 names, split into smaller batches.

## 2. Run the workflow

Open [Actions](https://github.com/mohamadiank/romdownload/actions/workflows/recover.yml), choose **Run workflow**, paste the array into projects and run on main. The default array is the known failures reported in the S6000 log, not a complete manifest scan. The workflow validates names against the upstream LineageOS manifest. The official AOSP server is tried first; the GitHub mirrors are fallbacks, not an independent proof of authenticity.

Successful jobs upload assets to a release tagged `oreo-r52-<run-id>`. A failed job does not cancel other projects. Retry failed jobs as needed; the metadata index is uploaded only after the parts. Releases are public. Use the temporary packs only for the ROM build and remove them when no longer needed. Respect upstream licenses.

## 3. Restore without replacing the checkout

From the same directory, replace the example tag with the actual release tag:

```sh
python3 "$HOME/S6000/tools/recover-oreo.py" restore oreo-r52-123456789
repo sync -l -j4
```

The restore tool downloads one project at a time, verifies part sizes and SHA-256 hashes, validates Git connectivity and commit identity, then fetches the tag into the existing Repo project's Git directory. It does not delete .repo or overwrite completed project refs. It reports failed or absent packs and exits nonzero if any missing AOSP dependency remains. It needs existing project metadata from the previous sync attempt. The original source remote remains unchanged.

Use Python 3.12+ (tar extraction filter). Allow sufficient free disk space for the packed data, temporary extraction and Git objects. Hosted runner disk space and upstream availability can still cause individual jobs to fail. If local-only sync fails for a LineageOS project, fetch that project directly from GitHub using normal repo sync. This workflow recovers source dependencies; it does not compile or flash the ROM.
