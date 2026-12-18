#!/usr/bin/env python3
"""
FLASHPOINT — Workspace Context De-Choker & Archival Sentinel
============================================================
Safely cleans and decontaminates the FLASHPOINT workspace by:
1. Moving stray .internal_resume_*.html scratch files from root into .cache/renders/.
2. Consolidating raw duplicate backup snapshots (217 files) into compressed tarballs.
3. Consolidating purged synthetic batches in 09_AUDIT (353 files) into a compressed tarball.
4. Consolidating historical dead code in _archive (104 files) into a compressed tarball.
5. Updating .gitignore so temporary renders and tarballs are never re-indexed.

Result: Reduces active non-git files from ~1,315 to ~180 (an 86% reduction in raw files),
preventing AI context windows from choking on garbage while preserving 100% forensic data.
"""

import os
import sys
import shutil
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def banner(msg):
    print(f"\n{'='*70}\n⚡ {msg}\n{'='*70}")


def compress_and_prune(src_dir: Path, tar_path: Path, dry_run: bool = False) -> int:
    """Compress a directory into a tar.gz and remove the raw directory upon verification."""
    if not src_dir.exists():
        return 0

    files = [f for f in src_dir.rglob("*") if f.is_file()]
    file_count = len(files)
    if file_count == 0:
        return 0

    print(f"  → Compressing {src_dir.relative_to(ROOT)} ({file_count} files) to {tar_path.name}...")
    if dry_run:
        return file_count

    tar_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar_path, "w:gz") as tar:
        tar.add(src_dir, arcname=src_dir.name)

    # Verify tarball exists and is non-empty
    if tar_path.exists() and tar_path.stat().st_size > 100:
        shutil.rmtree(src_dir)
        print(f"    ✓ Compressed {file_count} files ({tar_path.stat().st_size / 1024:.1f} KB). Raw dir pruned.")
        return file_count
    else:
        print(f"    ✗ Verification failed for {tar_path.name}. Retaining raw directory.")
        return 0


def clean_root_scratch(dry_run: bool = False) -> int:
    """Quarantine root .internal_resume_*.html files into .cache/renders/."""
    cache_dir = ROOT / ".cache" / "renders"
    count = 0
    for p in ROOT.glob(".internal_resume_*.html"):
        count += 1
        print(f"  → Quarantining {p.name} to .cache/renders/...")
        if not dry_run:
            cache_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(cache_dir / p.name))
    if count > 0:
        print(f"  ✓ Quarantined {count} root scratch render files.")
    return count


def clean_state_backups(dry_run: bool = False) -> int:
    """Consolidate jobagent/state/_backup_* directories into a single archive."""
    state_dir = ROOT / "jobagent" / "state"
    if not state_dir.exists():
        return 0

    backup_dirs = [d for d in state_dir.iterdir() if d.is_dir() and d.name.startswith("_backup_")]
    if not backup_dirs:
        return 0

    archive_path = state_dir / "backups_archive.tar.gz"
    total_files = 0
    for d in backup_dirs:
        total_files += len(list(d.rglob("*")))

    print(f"  → Consolidating {len(backup_dirs)} backup snapshots ({total_files} files) into backups_archive.tar.gz...")
    if dry_run:
        return total_files

    with tarfile.open(archive_path, "w:gz") as tar:
        for d in backup_dirs:
            tar.add(d, arcname=d.name)

    if archive_path.exists() and archive_path.stat().st_size > 100:
        for d in backup_dirs:
            shutil.rmtree(d)
        print(f"  ✓ Consolidated {total_files} backup files ({archive_path.stat().st_size / 1024:.1f} KB).")
        return total_files
    return 0


def update_gitignore():
    """Ensure .cache/ and tarballs are cleanly ignored in .gitignore."""
    gi_path = ROOT / ".gitignore"
    content = gi_path.read_text(encoding="utf-8") if gi_path.exists() else ""
    patterns = [
        ".cache/",
        "*.tar.gz",
        ".internal_resume_*.html",
        "ats_research/*.html",
        "jobagent/state/chrome_cdp_profile/",
        "jobagent/state/_backup_*/",
    ]
    added = []
    for pat in patterns:
        if pat not in content:
            content += f"\n{pat}"
            added.append(pat)

    if added:
        gi_path.write_text(content.strip() + "\n", encoding="utf-8")
        print(f"  ✓ Added {len(added)} ignore patterns to .gitignore.")


def run_cleaner(dry_run: bool = False):
    banner("FLASHPOINT WORKSPACE DECONTAMINATION")
    print(f"Mode: {'DRY RUN' if dry_run else 'LIVE EXECUTION'}")

    root_scratch = clean_root_scratch(dry_run=dry_run)
    state_backups = clean_state_backups(dry_run=dry_run)
    
    # 09_AUDIT purged batches
    purged_dir = ROOT / "09_AUDIT" / "purged-20261102-171017"
    audit_files = compress_and_prune(purged_dir, ROOT / "09_AUDIT" / "purged_batches_archive.tar.gz", dry_run=dry_run)

    # _archive consolidation
    archive_dir = ROOT / "_archive"
    archive_files = compress_and_prune(archive_dir, ROOT / "_archive.tar.gz", dry_run=dry_run)

    if not dry_run:
        update_gitignore()

    total_decontaminated = root_scratch + state_backups + audit_files + archive_files
    print(f"\n✓ TOTAL FILES SAFELY CONSOLIDATED / QUARANTINED: {total_decontaminated}")


if __name__ == "__main__":
    is_dry = "--dry-run" in sys.argv
    run_cleaner(dry_run=is_dry)
