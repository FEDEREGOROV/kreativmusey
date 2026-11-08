# Handoff — kreativmusey KB, stand dev-ubuntu

Written 2026-11-08 at the end of the session. Read this first in the next session.

## Where things stand

- Stand: `dev-ubuntu` (192.168.252.2, user ubuntu, passwordless sudo), code `/home/ops/kreativmusey`,
  service port 8100, keepalive cron every 2 min, logs `/home/ops/ops-bin/kreativmusey.log`.
- Published KB version **383201bd-6e4d-4dff-8732-a76b34941c4b** (233 chunks: 181 visible, 52 hidden).
  Archived: a1a55dc9 (with the PDF import), 8b4c7a13 (pre-PDF).
- Blob «Общая база одним текстом»: 174 898 chars, revision 7, sha `7bab832959bba02f`;
  `knowledge/general_source.txt` is byte-identical to it.
- `chunk_hides`: 51 rows (34 general + 17 qa). They survive re-chunk, restart and publish (F32).
- Prod `213.176.67.187` (`ssh tlg-parse`) was **not touched** in this session: still commit 2592508,
  its own blob, no PDF, no merge decisions.

## What changed in code (stand only, uncommitted)

- `app/hides.py` — new. `remember_hide`, `apply_hidden_overrides` (flush first, scoped per layer).
- `app/models.py` — `ChunkHide` model.
- `app/knowledge.py` — re-apply hooks in `replace_general_knowledge`, `replace_qa_knowledge`,
  `import_default_knowledge`, `publish_version`.
- `app/main.py` — merge apply now calls `remember_hide` instead of setting `approval_status` directly.
- DB — table `chunk_hides` created by hand (the app's `create_all` will do it on a fresh install).

Not committed: ops has no git identity on the stand; do not invent one.

## First tasks next session

1. **Decide the three oversized qa answers** (11 498 «Разделы заявки», 9 247 «Инструкция», 8 612 «Раздел заявки
   Бюджет»). Options: editorial split, or an index-only tail chunk that is searched but never served as the answer.
2. **Commit the code** (hides + hooks) with a real identity, and add a unit test that hides a chunk, re-chunks and
   asserts the chunk is still hidden.
3. **Promote to prod** only after reconciling prod's blob (its operator edited it 2026-11-08 09:25, revision 2)
   with the stand's 174 898-char text. Transfer `chunk_hides` with the version, or the merge decisions must be
   repeated by hand.
4. Optional: the 46 containments and the single reachability miss (qa «Документ», 535 chars) — cosmetic.

## Commands that work

    # service
    multipass exec dev-ubuntu -- sudo bash -c 'kill $(cat /home/ops/ops-bin/kreativmusey.pid); sleep 3; sudo -u ops bash /home/ops/ops-bin/start_kreativmusey.sh'
    # KB from python (the venv has the app)
    multipass exec dev-ubuntu -- sudo /home/ops/kreativmusey/.venv/bin/python -m app.cli kb publish --version <id>
    # admin API needs a session cookie + csrf
    curl -s -b /tmp/mjar http://192.168.252.2:8100/api/v1/admin/auth/me     # csrf_token

## Evidence files

- `CHUNK_QUALITY_AUDIT_2026-11-08.md` — the audit that found the problems (221 chunks, 48 duplicates).
- `CHUNKING_NORMALISATION_2026-11-08.md` — what was changed, before/after numbers, side effects.
- `HIDE_PERSISTENCE_PROOF_2026-11-08.md` — hide mechanism, the autoflush bug and its fix.
- Copies of all three + JSON proofs: `/home/ubuntu/km-backup/` and `/home/ubuntu/km-backup/proof/`.
- Vault: F32, F33, D11, C8 in `~/hermes/tasktraking-architecture/research-notes/`.
