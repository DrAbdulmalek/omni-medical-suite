#!/usr/bin/env bash
# =============================================================================
# audit-lfs-coverage.sh — LFS consistency audit (rewritten 2026-12-15)
# =============================================================================
# الفلسفة: التحقق من الاتساق بين .gitattributes والكائنات المخزنة في HEAD،
# لا فرض تغطية LFS على الملفات الكبيرة. الجولة الأولى (P1-4) أعلنت LFS لملفات
# مخزنة كمحتوى حقيقي (237 ملفاً، 325MB) دون ترحيل، فتلوثت شجرة العمل عند كل
# checkout في CI وفشل Nightly #192-#200. بعد محاذاة القواعد (2026-12-15):
#   ✓ مسار يعلنه filter=lfs ومخزونه مؤشر       = سليم
#   ✗ مسار يعلنه filter=lfs ومخزونه محتوى حقيقي = خلل (strict: فشل)
#   ✗ مخزون مؤشر بلا نمط يغطيه                  = خلل (strict: فشل)
#   ℹ  محتوى حقيقي >1MB                          = تقرير إعلامي (قرار 2026-12-15:
#      ترحيلها إلى LFS يستهلك نطاق استنساخ CI اليومي ويستنزف الحصة المجانية)
# الفحص يعتمد على كائنات HEAD (مستقل عن حالة smudge لشجرة العمل المحلية).
#
# Usage:
#   ./scripts/audit-lfs-coverage.sh           # report only
#   ./scripts/audit-lfs-coverage.sh --strict  # exit 1 on any inconsistency
# =============================================================================
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
STRICT=0
[[ "${1:-}" == "--strict" ]] && STRICT=1
export GIT_AUDIT_STRICT="$STRICT"
exec python3 "$SCRIPT_DIR/audit_lfs_core.py" "$ROOT_DIR"
