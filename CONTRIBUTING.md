# Contributing

`master`/`main` is protected: changes go through a pull request.

## Workflow

1. Fork the repository (or create a branch in the upstream repo if you have
   write access).
2. Branch from `master`:

   ```bash
   git switch -c feat/short-description
   ```

3. Make the change and run the host tests:

   ```bash
   cmake -S . -B build -G Ninja \
     -DTEMPLATE_BUILD_EXTENSION=OFF \
     -DTEMPLATE_CXX_STANDARD=20 \
     -DCMAKE_CXX_COMPILER=clang++
   cmake --build build
   ctest --test-dir build --output-on-failure
   ```

4. Push the branch and open a PR. Required checks:

   - `lint workflows` (actionlint)
   - `host tests (Linux)`
   - `plugin (Linux)` / `plugin (Windows)`

5. Do not commit generated `*.smx`, `dist/`, logs, credentials or packages.

## Release flow

- Bump `version` in `plugins/bucket_sync.sp` in a PR.
- Merge the PR to `master`/`main`.
- `.github/workflows/version-release.yml` detects the version change and
  creates `v<version>` + a GitHub release with Linux/Windows plugin packages.
- The Linux extension is built by the release pipeline with the LLVM/clang
  image; it is not built by the default PR CI.

## Local CI equivalents

```bash
bash scripts/check_native_abi.sh
ctest --test-dir build --output-on-failure
```

Workflow lint:

```bash
# actionlint from https://github.com/rhysd/actionlint
actionlint .github/workflows/*.yml
```
