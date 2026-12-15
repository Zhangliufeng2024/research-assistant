#!/usr/bin/env python3
"""
Chinese Research Grant Deadline Tracker

Tracks submission cycles for major Chinese funding agencies (NSFC, MOST, NSSFC,
provincial natural science foundations, and China Postdoctoral Science Foundation)
and generates working-backwards preparation timelines.

Example (frozen-safe inside run_python):
    run_script(
        f"{WS}/.claude/skills/research-grants/scripts/deadline_tracker.py",
        ["--agency", "NSFC", "--mechanism", "General", "--deadline", "2027-03-15"],
    )
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

DEADLINES: dict[str, dict[str, dict[str, object]]] = {
    "NSFC": {
        "General": {
            "label": "面上项目 (General Program)",
            "deadlines": ["March (annual, 集中接收期; host university due 1-2 weeks earlier)"],
            "cycle": "Annual",
            "typical_review": "5-6 months",
            "typical_award": "August announcement; starts January next year (4 years)",
        },
        "Youth": {
            "label": "青年科学基金项目 (C类/原青年, lump-sum budget)",
            "deadlines": ["March (annual, 集中接收期)"],
            "cycle": "Annual",
            "typical_review": "5-6 months",
            "typical_award": "August announcement; starts January next year (3 years)",
        },
        "Key": {
            "label": "重点项目 (Key Program)",
            "deadlines": ["March (annual, 集中接收期)"],
            "cycle": "Annual",
            "typical_review": "5-6 months (correspondence + panel defense)",
            "typical_award": "August announcement; starts January next year (4-5 years)",
        },
        "RFIS": {
            "label": "外国学者研究基金项目 (Research Fund for International Scientists)",
            "deadlines": ["March (annual, 集中接收期; check annual guide for autumn round)"],
            "cycle": "Annual / Biannual",
            "typical_review": "4-6 months",
            "typical_award": "1-3 years; English or Chinese proposal supported",
        },
    },
    "MOST": {
        "Key_RD": {
            "label": "国家重点研发计划 (National Key R&D Program)",
            "deadlines": ["Varies by annual guide (typically May-July)"],
            "cycle": "Annual",
            "typical_review": "3-5 months",
            "typical_award": "3-5 years",
        },
        "Foreign_Expert": {
            "label": "国家外国专家项目 (MOST Foreign Expert Program)",
            "deadlines": ["Varies by institutional quota (typically Q1-Q2)"],
            "cycle": "Annual",
            "typical_review": "2-4 months",
            "typical_award": "1-2 years (submitted via host university international office)",
        },
    },
    "NSSFC": {
        "General": {
            "label": "国家社会科学基金一般/青年/重点项目",
            "deadlines": ["April-May (annual)"],
            "cycle": "Annual",
            "typical_review": "4-5 months",
            "typical_award": "3-5 years",
        },
    },
    "PROVINCIAL": {
        "Zhejiang": {
            "label": "浙江省自然科学基金 (一般/青年/重点)",
            "deadlines": ["March-April (annual)"],
            "cycle": "Annual",
            "typical_review": "3-5 months",
            "typical_award": "2-3 years",
        },
        "Jiangsu": {
            "label": "江苏省自然科学基金",
            "deadlines": ["February-March (annual)"],
            "cycle": "Annual",
            "typical_review": "3-5 months",
            "typical_award": "3 years",
        },
        "Guangdong": {
            "label": "广东省自然科学基金",
            "deadlines": ["Varies by annual call (typically Q2-Q3)"],
            "cycle": "Annual",
            "typical_review": "3-5 months",
            "typical_award": "2-3 years",
        },
        "Beijing": {
            "label": "北京市自然科学基金",
            "deadlines": ["April-May (annual)"],
            "cycle": "Annual",
            "typical_review": "4-6 months",
            "typical_award": "2-3 years",
        },
        "Shanghai": {
            "label": "上海市自然科学基金",
            "deadlines": ["Varies by annual call"],
            "cycle": "Annual",
            "typical_review": "3-5 months",
            "typical_award": "2-3 years",
        },
    },
    "POSTDOC": {
        "General": {
            "label": "中国博士后科学基金面上资助",
            "deadlines": ["March and September (biannual)"],
            "cycle": "Biannual",
            "typical_review": "2-3 months",
            "typical_award": "Up to 2 years",
        },
        "Special": {
            "label": "中国博士后科学基金特别资助",
            "deadlines": ["March-April (annual)"],
            "cycle": "Annual",
            "typical_review": "2-3 months",
            "typical_award": "1-2 years",
        },
    },
}


def generate_timeline(deadline_str: str, weeks_before: int = 16) -> list[dict[str, str]]:
    """Generate a working-backwards milestone schedule for a Chinese grant deadline."""
    deadline = datetime.strptime(deadline_str, "%Y-%m-%d")
    milestones = [
        (weeks_before, "选题定调、核对当年指南与一级/二级申请代码"),
        (max(12, weeks_before - 4), "补齐关键预实验数据与代表作清单（核验 DOI）"),
        (10, "完成《立项依据》与《关键科学问题》初稿"),
        (6, "完成《研究内容》《技术路线》与可行性分析初稿"),
        (4, "编制财教〔2021〕177 号三类直接费用预算（或确认包干制）"),
        (3, "邀请 2-3 位小同行专家模拟函评（红队修改）"),
        (2, "依托单位科研院/科技处形式审查与 ISIS 系统预提交"),
        (1, "完成合作单位签章、伦理审查与查重定稿"),
        (0, "正式提交基金委系统并留存 PDF 归档"),
    ]
    schedule: list[dict[str, str]] = []
    for offset_weeks, task in milestones:
        target = deadline - timedelta(weeks=offset_weeks)
        schedule.append(
            {
                "date": target.strftime("%Y-%m-%d"),
                "relative": f"T-{offset_weeks}w" if offset_weeks else "T-0",
                "milestone": task,
            }
        )
    return schedule


def main() -> int:
    parser = argparse.ArgumentParser(description="Chinese Research Grant Deadline Tracker")
    parser.add_argument("--agency", help="Funding agency (NSFC, MOST, NSSFC, PROVINCIAL, POSTDOC)")
    parser.add_argument("--mechanism", help="Program mechanism (e.g. General, Youth, Key, RFIS)")
    parser.add_argument("--deadline", help="Target submission date (YYYY-MM-DD)")
    parser.add_argument("--list-agencies", action="store_true", help="List supported Chinese funding agencies")
    parser.add_argument("--list-mechanisms", metavar="AGENCY", help="List mechanisms for an agency")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    args = parser.parse_args()

    if args.list_agencies:
        agencies = sorted(DEADLINES.keys())
        if args.json:
            print(json.dumps({"agencies": agencies}, ensure_ascii=False, indent=2))
        else:
            print("Supported Chinese funding agencies:")
            for ag in agencies:
                print(f"  - {ag}: {', '.join(DEADLINES[ag].keys())}")
        return 0

    if args.list_mechanisms:
        ag = args.list_mechanisms.upper()
        if ag not in DEADLINES:
            print(f"Unknown agency: {ag}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(DEADLINES[ag], ensure_ascii=False, indent=2))
        else:
            print(f"Mechanisms for {ag}:")
            for mech, info in DEADLINES[ag].items():
                print(f"  - {mech}: {info['label']} ({info['cycle']})")
        return 0

    if not args.deadline:
        parser.print_help()
        return 1

    ag = (args.agency or "NSFC").upper()
    mech = args.mechanism or "General"
    info = DEADLINES.get(ag, {}).get(mech)
    schedule = generate_timeline(args.deadline)

    if args.json:
        print(
            json.dumps(
                {
                    "agency": ag,
                    "mechanism": mech,
                    "info": info,
                    "deadline": args.deadline,
                    "schedule": schedule,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"=== {ag} / {mech} — Target Deadline: {args.deadline} ===")
        if info:
            print(f"Program: {info['label']}")
            print(f"Cycle: {info['cycle']} | Review: {info['typical_review']}")
        print("\nWorking-Backwards Schedule:")
        for item in schedule:
            print(f"  [{item['relative']:>5}] {item['date']}  {item['milestone']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
