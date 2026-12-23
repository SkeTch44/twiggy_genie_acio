"""Static security audit: secrets in repo, dangerous patterns, auth surface.
Run: python scripts/security_audit.py  (exit 1 on findings)"""
import re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
findings = []
tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.splitlines()
secret_re = re.compile(r"(AIza[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z]{20,}|postgres(ql)?://[^/\s:]+:[^@\s]+@|BEGIN (RSA |EC )?PRIVATE KEY)")
for name in tracked:
    p = ROOT / name
    if p.suffix in (".png", ".jpg", ".pdf", ".zip") or not p.is_file():
        continue
    text = p.read_text(errors="ignore")
    for m in secret_re.finditer(text):
        if any(x in m.group(0) for x in ("twiggy-local-only", "<redacted>", "USER:PASSWORD")):
            continue
        findings.append(f"possible secret in {name}: {m.group(0)[:12]}...")
    if name.endswith(".py") and name != "scripts/security_audit.py" and re.search(r"\beval\(|\bexec\(|shell=True", text):
        findings.append(f"dangerous execution pattern in {name}")
for required in ("backend/app/guardrails.py", "backend/app/mcp_contract.py", ".gitignore"):
    if required not in tracked:
        findings.append(f"missing {required}")
print("\n".join(findings) if findings else "security audit: clean")
sys.exit(1 if findings else 0)
