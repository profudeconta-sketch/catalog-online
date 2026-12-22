"""Intrare pentru GitHub Actions privat. Jurnal strict sumar, fără date de elev."""
import json
import os
import sys
from individual_report_publication import publish_due_report

def main():
    try:
        result=publish_due_report(os.environ.get("GITHUB_TOKEN",""))
        print(json.dumps({k:result[k] for k in ("status","count","interval","missing","commit") if k in result},ensure_ascii=False))
        return 0
    except Exception as exc:
        # Jurnalul nu conține stacktrace, date școlare, tokenuri sau conținut PDF.
        print(json.dumps({"status":"BLOCKED","error_type":type(exc).__name__}))
        return 1
if __name__=="__main__":
    sys.exit(main())
