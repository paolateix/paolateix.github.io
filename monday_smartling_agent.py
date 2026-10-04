#!/usr/bin/env python3
"""
Monday + Smartling automation agent

For subitems on board 9991668759 where ETA = yesterday:
  1. Parse the Smartling URL in the Task Link column
  2. Get string UIDs from Smartling (by tag filter) and check locale status
  3. Publish any locales that have translations in progress (not yet published)
  4. Comment on the Monday subitem tagging Sanne Heijmans with the published languages
  5. Set Task Status to Done
"""

import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, unquote, urlparse

import requests

DOTENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
BOARD_ID = 9991668759

# On Sundays, look back at Friday (skip Saturday which has no deadlines)
_today = date.today()
YESTERDAY = (
    (_today - timedelta(days=2)) if _today.weekday() == 6  # Sunday → Friday
    else (_today - timedelta(days=1))
).strftime("%Y-%m-%d")
SANNE_USER_ID = 217591
YURI_MONDAY_USER_ID = 17121053
EINAT_MONDAY_USER_ID = 23276230
SANNE_SLACK_ID = "UGGPA6LS0"
YURI_SLACK_ID = "U01EATB21GW"
EINAT_SLACK_ID = "U028184JT8A"

# Subitem column IDs
TASK_STATUS_COL = "color_mkyf691e"
ETA_COL = "date0"
TASK_LINK_COL = "link_mkvq6z0h"
CONTENT_SCORE_COL = "color_mm3qayc2"

# Subitem name prefixes exempted from the default RED hold-and-report rule
RED_EXCEPTION_PREFIXES = ("[Dev Center]", "[Email]")

# Per-language status column IDs on subitems
LANG_STATUS_COLS = {
    "FR": "color_mkvqnrh5",
    "DE": "color_mkvqh7v2",
    "ES": "color_mkvq2vtd",
    "JA": "color_mkvqdhfp",
    "PT": "color_mkvqdcny",
    "IT": "color_mkvqej59",
    "KO": "color_mkvqb6qs",
    "NL": "color_mkvqsw28",
    "TR": "color_mkvqvac0",
    "DA": "color_mkvqas0w",
    "UK": "color_mkvqrkq4",
    "CS": "color_mkvq5mak",
    "ID": "color_mkvqc4zs",
    "NO": "color_mkvq1ws8",
    "PL": "color_mkvqqr2z",
    "RU": "color_mkvqre50",
    "SV": "color_mkvqv754",
    "TH": "color_mkvqkx6v",
    "VI": "color_mkvq5s4f",
    "ZH": "color_mkvqjhc9",
    "HI": "color_mkzj6fx9",
    "Arabic": "color_mkvq3qg1",
    "Bulgarian": "color_mkvqeba7",
    "Catalan": "color_mkvqcby7",
    "Croatian": "color_mkvqftbd",
    "Finnish": "color_mkvqtm9m",
    "Greek": "color_mkvqzksg",
    "Hebrew": "color_mkvqqcfj",
    "Hungarian": "color_mkvqdw4k",
    "Latvian": "color_mkvq54ea",
    "Lithuanian": "color_mkvqp4xd",
    "Romanian": "color_mkvqdrqd",
    "Malay": "color_mkvqdmw3",
    "Slovak": "color_mkvq5br3",
    "Slovenian": "color_mkvqbyw4",
    "Tagalog": "color_mkvqam7b",
}

# Candidate Smartling locale IDs per Monday language label
LANG_TO_LOCALES = {
    "FR": ["fr-FR"],
    "DE": ["de-DE"],
    "ES": ["es"],
    "JA": ["ja-JP"],
    "PT": ["pt-BR", "pt-PT"],
    "IT": ["it-IT"],
    "KO": ["ko-KR"],
    "NL": ["nl-NL"],
    "TR": ["tr-TR"],
    "DA": ["da-DK"],
    "UK": ["uk-UA"],
    "CS": ["cs-CZ"],
    "ID": ["id-ID"],
    "NO": ["no-NO", "nb-NO"],
    "PL": ["pl-PL"],
    "RU": ["ru-RU"],
    "SV": ["sv-SE"],
    "TH": ["th-TH"],
    "VI": ["vi-VN"],
    "ZH": ["zh-TW", "zh-CN", "zh-Hans"],
    "HI": ["hi-IN"],
    "Arabic": ["ar"],
    "Bulgarian": ["bg-BG"],
    "Catalan": ["ca-ES"],
    "Croatian": ["hr-HR"],
    "Finnish": ["fi-FI"],
    "Greek": ["el-GR"],
    "Hebrew": ["he-IL"],
    "Hungarian": ["hu-HU"],
    "Latvian": ["lv-LV"],
    "Lithuanian": ["lt-LT"],
    "Romanian": ["ro-RO"],
    "Malay": ["ms-MY"],
    "Slovak": ["sk-SK"],
    "Slovenian": ["sl-SI"],
    "Tagalog": ["tl-PH"],
}

# Status texts on Monday that mean "not needed / already done"
SKIP_STATUSES = {"done", "no need", "n/a", ""}


def load_env():
    env = {}
    with open(DOTENV_PATH) as f:
        for line in f:
            line = line.strip()
            if line and "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


# ── Monday helpers ────────────────────────────────────────────────────────────

def monday_query(query, variables=None):
    env = load_env()
    headers = {
        "Authorization": env["MONDAY_API_TOKEN"],
        "Content-Type": "application/json",
        "API-Version": "2024-01",
    }
    payload = {"query": query}
    if variables:
        payload["variables"] = variables
    for attempt in range(4):
        r = requests.post("https://api.monday.com/v2", json=payload, headers=headers, timeout=30)
        if r.status_code == 429:
            import time; time.sleep(10 * (attempt + 1))
            continue
        r.raise_for_status()
        data = r.json()
        if "errors" in data:
            raise RuntimeError(f"Monday API error: {data['errors']}")
        return data["data"]
    r.raise_for_status()


SUBITEMS_BOARD_ID = 9991673115  # "Subitems of Product Localization Tasks"


REVIEWED_TASKS_ITEM_ID = 12180635204  # "Reviewed tasks" parent item

def get_subitems_overdue():
    """
    Fetch subitems directly from the 'Reviewed tasks' parent item (12180635204),
    then filter locally for ETA <= today and status != Done.
    Much faster than scanning the whole subitems board.
    """
    from datetime import timezone
    israel_now = datetime.now(timezone.utc) + timedelta(hours=3)
    today = israel_now.date()
    tomorrow = today + timedelta(days=1)
    results = []

    q = """
    {
      items(ids: [12180635204]) {
        subitems {
          id name
          board { id }
          column_values { id type text value }
        }
      }
    }
    """
    data = monday_query(q)
    subitems = data["items"][0]["subitems"] if data["items"] else []
    print(f"[debug] {len(subitems)} subitems fetched from parent item, today={today}")

    for sub in subitems:
        cv_map = {cv["id"]: cv for cv in sub["column_values"]}

        # Filter by ETA < today
        eta_cv = cv_map.get(ETA_COL, {})
        eta_text = (eta_cv.get("text") or "").strip()
        if not eta_text:
            print(f"[debug] skip '{sub['name']}': no ETA")
            continue
        try:
            eta_date = date.fromisoformat(eta_text)
        except ValueError:
            print(f"[debug] skip '{sub['name']}': bad ETA '{eta_text}'")
            continue
        if eta_date >= today:
            print(f"[debug] skip '{sub['name']}': ETA {eta_text} not overdue")
            continue

        # Filter out already Done
        status_cv = cv_map.get(TASK_STATUS_COL, {})
        status_text = (status_cv.get("text") or "").strip().lower()
        if status_text == "done":
            print(f"[debug] skip '{sub['name']}': status=done")
            continue

        results.append({
            "subitem_id": sub["id"],
            "board_id": sub["board"]["id"],
            "subitem_name": sub["name"],
            "parent_name": "Reviewed tasks",
            "cv_map": cv_map,
        })

    return results


def get_content_score(cv_map):
    """Return the Content Score label ('red'/'yellow'/'green'/'' ) lowercased."""
    cv = cv_map.get(CONTENT_SCORE_COL) or {}
    return (cv.get("text") or "").strip().lower()


def has_red_exception_prefix(subitem_name):
    """RED-score subitems starting with one of these prefixes publish instead of hold."""
    name = (subitem_name or "").strip()
    return name.startswith(RED_EXCEPTION_PREFIXES)


def get_in_progress_languages(cv_map):
    """Return Monday language labels whose status isn't Done / No Need / N/A."""
    langs = []
    for lang, col_id in LANG_STATUS_COLS.items():
        cv = cv_map.get(col_id) or {}
        status = (cv.get("text") or "").strip().lower()
        if status not in SKIP_STATUSES:
            langs.append(lang)
    return langs


def post_monday_comment(subitem_id, language_names):
    """Create an update on the subitem and notify Sanne and Yuri."""
    lang_list = ", ".join(language_names)
    body = (
        f'I published the following languages: {lang_list}. '
        f'<a href="https://wix.monday.com/users/{SANNE_USER_ID}" '
        f'data-mention-id="{SANNE_USER_ID}" data-mention-type="user" '
        f'class="mention">@Sanne Heijmans</a> '
        f'<a href="https://wix.monday.com/users/{YURI_MONDAY_USER_ID}" '
        f'data-mention-id="{YURI_MONDAY_USER_ID}" data-mention-type="user" '
        f'class="mention">@Yuri Gidor</a> '
        f'<a href="https://wix.monday.com/users/{EINAT_MONDAY_USER_ID}" '
        f'data-mention-id="{EINAT_MONDAY_USER_ID}" data-mention-type="user" '
        f'class="mention">@Einat Lev</a>'
    )
    q = """
    mutation($item_id: ID!, $body: String!) {
      create_update(item_id: $item_id, body: $body) { id }
    }
    """
    result = monday_query(q, {"item_id": subitem_id, "body": body})
    update_id = result.get("create_update", {}).get("id")
    if update_id:
        notification_text = f"Languages published: {lang_list}"
        _send_notification(str(SANNE_USER_ID), str(update_id), notification_text, "Post")
        _send_notification(str(YURI_MONDAY_USER_ID), str(update_id), notification_text, "Post")
        _send_notification(str(EINAT_MONDAY_USER_ID), str(update_id), notification_text, "Post")


def post_languages_in_progress_comment(subitem_id, language_names):
    """Create an update on the subitem reporting held-back languages, tagging Sanne/Yuri/Einat."""
    report_text = f"Languages in progress: {', '.join(language_names)}"
    body = (
        f"{report_text} "
        f'<a href="https://wix.monday.com/users/{SANNE_USER_ID}" '
        f'data-mention-id="{SANNE_USER_ID}" data-mention-type="user" '
        f'class="mention">@Sanne Heijmans</a> '
        f'<a href="https://wix.monday.com/users/{YURI_MONDAY_USER_ID}" '
        f'data-mention-id="{YURI_MONDAY_USER_ID}" data-mention-type="user" '
        f'class="mention">@Yuri Gidor</a> '
        f'<a href="https://wix.monday.com/users/{EINAT_MONDAY_USER_ID}" '
        f'data-mention-id="{EINAT_MONDAY_USER_ID}" data-mention-type="user" '
        f'class="mention">@Einat Lev</a>'
    )
    q = """
    mutation($item_id: ID!, $body: String!) {
      create_update(item_id: $item_id, body: $body) { id }
    }
    """
    result = monday_query(q, {"item_id": subitem_id, "body": body})
    update_id = result.get("create_update", {}).get("id")
    if update_id:
        _send_notification(str(SANNE_USER_ID), str(update_id), report_text, "Post")
        _send_notification(str(YURI_MONDAY_USER_ID), str(update_id), report_text, "Post")
        _send_notification(str(EINAT_MONDAY_USER_ID), str(update_id), report_text, "Post")


def _send_notification(user_id, target_id, text, target_type):
    """Send a Monday notification via the notifications API."""
    q = """
    mutation($user_id: ID!, $target_id: ID!, $text: String!, $target_type: NotificationTargetType!) {
      create_notification(user_id: $user_id, target_id: $target_id, text: $text, target_type: $target_type) {
        text
      }
    }
    """
    try:
        monday_query(q, {"user_id": user_id, "target_id": target_id,
                         "text": text, "target_type": target_type})
    except Exception as e:
        print(f"    Warning: could not send notification to Sanne: {e}")


def set_task_status_done(subitem_id, board_id):
    """Set Task Status column to Done on the subitem."""
    q = """
    mutation($board_id: ID!, $item_id: ID!, $column_id: String!, $value: JSON!) {
      change_column_value(
        board_id: $board_id
        item_id: $item_id
        column_id: $column_id
        value: $value
      ) { id }
    }
    """
    monday_query(q, {
        "board_id": str(board_id),
        "item_id": subitem_id,
        "column_id": TASK_STATUS_COL,
        "value": json.dumps({"label": "Done"}),
    })


# ── Smartling helpers ─────────────────────────────────────────────────────────

_sl_token = None


def smartling_token():
    global _sl_token
    if _sl_token:
        return _sl_token
    env = load_env()
    r = requests.post(
        "https://api.smartling.com/auth-api/v2/authenticate",
        json={"userIdentifier": env["SMARTLING_USER_ID"],
              "userSecret": env["SMARTLING_USER_SECRET"]},
        timeout=30,
    )
    r.raise_for_status()
    _sl_token = r.json()["response"]["data"]["accessToken"]
    return _sl_token


def sl_get(path, params=None):
    r = requests.get(
        f"https://api.smartling.com{path}",
        headers={"Authorization": f"Bearer {smartling_token()}"},
        params=params,
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["response"]["data"]


def sl_post(path, body):
    r = requests.post(
        f"https://api.smartling.com{path}",
        headers={"Authorization": f"Bearer {smartling_token()}",
                 "Content-Type": "application/json"},
        json=body,
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["response"]["data"]


def parse_smartling_url(url):
    """Return (project_id, job_id, tags, key_names) from a Smartling URL.
    Supports both job URLs (/jobs/<id>) and strings filter URLs.
    """
    parsed = urlparse(url)
    m = re.search(r"/projects/([^/]+)/", parsed.path)
    if not m:
        return None, None, [], []
    project_id = m.group(1)

    # Detect job URL: /strings/jobs/<job_uid>
    job_m = re.search(r"/jobs/([^/?]+)", parsed.path)
    job_id = job_m.group(1) if job_m else None

    params = parse_qs(parsed.query)

    # Also detect job UIDs from translationJobsFilter query param
    if not job_id:
        job_uids = params.get("translationJobsFilter.translationJobUids[]", [])
        if job_uids:
            job_id = unquote(job_uids[0])  # use first job UID

    tags = [unquote(t) for t in params.get("tagsFilter.keywords[]", [])]
    keys = [unquote(k) for k in params.get("keyVariantFilter.keyword[]", [])]
    file_uris = [unquote(u) for u in params.get("urlsFilter.urls", [])]
    return project_id, job_id, tags, keys, file_uris


_tag_uid_cache = {}

def get_string_uids_by_tag(project_id, tag):
    """Return all string hashcodes in a project matching a tag via the translations API."""
    cache_key = (project_id, tag)
    if cache_key in _tag_uid_cache:
        return _tag_uid_cache[cache_key]
    # Use the translations endpoint with tagName filter to discover hashcodes
    # We sample one locale to get the hashcodes (they're the same across locales)
    locales = get_project_locale_ids(project_id)
    if not locales:
        return []
    sample_locale = sorted(locales)[0]
    uids, offset = [], 0
    while True:
        r = requests.get(
            f"https://api.smartling.com/strings-api/v2/projects/{project_id}/translations",
            headers={"Authorization": f"Bearer {smartling_token()}"},
            params={"targetLocaleId": sample_locale, "tagName": tag, "limit": 500, "offset": offset},
            timeout=30,
        )
        r.raise_for_status()
        data = r.json()["response"]["data"]
        items = data.get("items", [])
        uids.extend(item["hashcode"] for item in items if "hashcode" in item)
        if len(items) < 500:
            break
        offset += 500
    _tag_uid_cache[cache_key] = uids
    return uids


def _resolve_file_uri(project_id, file_uri):
    """Return the exact Smartling file URI, using prefix search if the exact name has a timestamp suffix."""
    r = requests.get(
        f"https://api.smartling.com/files-api/v2/projects/{project_id}/files/list",
        headers={"Authorization": f"Bearer {smartling_token()}"},
        params={"uriMask": file_uri, "limit": 10},
        timeout=30,
    )
    r.raise_for_status()
    items = r.json()["response"]["data"].get("items", [])
    if items:
        return items[0]["fileUri"]
    return file_uri  # fall back to original


def get_string_uids_by_file_uri(project_id, file_uri):
    """Return hashcodes for all strings in a project with a matching file URI."""
    cache_key = (project_id, "file:" + file_uri)
    if cache_key in _tag_uid_cache:
        return _tag_uid_cache[cache_key]
    locales = get_project_locale_ids(project_id)
    if not locales:
        return []
    exact_uri = _resolve_file_uri(project_id, file_uri)
    print(f"[debug] file_uri lookup: resolved '{file_uri}' -> '{exact_uri}' in project {project_id}")
    # Try locales until one returns results (some locales may not have this file)
    sample_locale = None
    for loc in sorted(locales):
        r = requests.get(
            f"https://api.smartling.com/strings-api/v2/projects/{project_id}/translations",
            headers={"Authorization": f"Bearer {smartling_token()}"},
            params={"targetLocaleId": loc, "fileUri": exact_uri, "limit": 1},
            timeout=30,
        )
        r.raise_for_status()
        count = r.json()["response"]["data"].get("totalCount") or 0
        if count > 0:
            sample_locale = loc
            print(f"[debug] file_uri lookup: found {count} strings in locale {loc}")
            break
    if not sample_locale:
        print(f"[debug] file_uri lookup: no strings found in any locale for '{exact_uri}'")
        _tag_uid_cache[cache_key] = []
        return []
    uids, offset = [], 0
    while True:
        r = requests.get(
            f"https://api.smartling.com/strings-api/v2/projects/{project_id}/translations",
            headers={"Authorization": f"Bearer {smartling_token()}"},
            params={"targetLocaleId": sample_locale, "fileUri": exact_uri, "limit": 500, "offset": offset},
            timeout=30,
        )
        r.raise_for_status()
        data = r.json()["response"]["data"]
        items = data.get("items", [])
        uids.extend(item["hashcode"] for item in items if "hashcode" in item)
        if len(items) < 500:
            break
        offset += 500
    _tag_uid_cache[cache_key] = uids
    return uids


def get_string_uids_by_key(project_id, key_name):
    """Return hashcodes for strings matching a key name (keyVariantFilter)."""
    cache_key = (project_id, "key:" + key_name)
    if cache_key in _tag_uid_cache:
        return _tag_uid_cache[cache_key]
    locales = get_project_locale_ids(project_id)
    if not locales:
        return []
    locale = sorted(locales)[0]
    uids, offset = [], 0
    while True:
        r = requests.get(
            f"https://api.smartling.com/strings-api/v2/projects/{project_id}/translations",
            headers={"Authorization": f"Bearer {smartling_token()}"},
            params={"targetLocaleId": locale, "keyName": key_name, "limit": 500, "offset": offset},
            timeout=30,
        )
        r.raise_for_status()
        data = r.json()["response"]["data"]
        items = data.get("items", [])
        uids.extend(item["hashcode"] for item in items if "hashcode" in item)
        if len(items) < 500:
            break
        offset += 500
    _tag_uid_cache[cache_key] = uids
    return uids


def get_string_uids_by_job(project_id, job_id):
    """Return all string hashcodes associated with a Smartling job."""
    cache_key = (project_id, job_id)
    if cache_key in _tag_uid_cache:
        return _tag_uid_cache[cache_key]
    uids, offset = [], 0
    while True:
        try:
            data = sl_get(
                f"/jobs-api/v3/projects/{project_id}/jobs/{job_id}/strings",
                {"limit": 500, "offset": offset},
            )
            items = data.get("items", [])
            uids.extend(item["hashcode"] for item in items if "hashcode" in item)
            if len(items) < 500:
                break
            offset += 500
        except Exception as e:
            print(f"    Warning: could not fetch job strings: {e}")
            break
    _tag_uid_cache[cache_key] = uids
    return uids


_locale_cache = {}

def get_project_locale_ids(project_id):
    """Return the set of locale IDs configured on the project (cached per project)."""
    if project_id in _locale_cache:
        return _locale_cache[project_id]
    try:
        data = sl_get(f"/projects-api/v2/projects/{project_id}")
        result = {loc["localeId"] for loc in data.get("targetLocales", [])}
        _locale_cache[project_id] = result
        return result
    except Exception as e:
        print(f"    Warning: could not fetch project locales: {e}")
        return set()


def get_inprogress_locale_ids_for_job(project_id, job_id):
    """Return locale IDs that have unpublished strings in the job."""
    progress = sl_get(f"/jobs-api/v3/projects/{project_id}/jobs/{job_id}/progress")
    result = []
    for item in progress.get("contentProgressReport", []):
        loc = item.get("targetLocaleId", "")
        for workflow in item.get("workflowProgressReportList", []):
            for step in workflow.get("workflowStepSummaryReportItemList", []):
                step_name = (step.get("workflowStepName") or "").lower()
                if "publish" in step_name:
                    continue
                if any(isinstance(v, (int, float)) and v > 0 for v in step.values()):
                    result.append(loc)
                    break
    return result


def get_job_hashcodes(project_id, job_id):
    """Return unique string hashcodes for all strings in a job."""
    r = requests.get(
        f"https://api.smartling.com/jobs-api/v3/projects/{project_id}/jobs/{job_id}/strings",
        headers={"Authorization": f"Bearer {smartling_token()}"},
        timeout=30,
    )
    r.raise_for_status()
    items = r.json()["response"]["data"].get("items", [])
    return list(set(item["hashcode"] for item in items if item.get("hashcode")))


def submit_strings_to_published(project_id, locale_ids, hashcodes):
    """
    Submit strings from Human Review to Published via Smartling GQL.
    Uses submitStringsByFilter mutation with inline args (no variables) to
    avoid per-project type-coercion issues in the GQL schema.
    Returns list of locale_ids that were successfully submitted.
    """
    if not locale_ids or not hashcodes:
        return []
    tok = smartling_token()
    url = (
        f"https://dashboard.smartling.com/p/strings-view-service-graphql-api"
        f"/v2/projects/{project_id}/graphql"
    )
    headers = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}

    def _gql_str_list(items):
        return "[" + ", ".join(f'"{v}"' for v in items) + "]"

    published = []
    for locale_id in locale_ids:
        try:
            inline_filters = (
                f'[{{localeIds: {_gql_str_list([locale_id])}, '
                f'hashcodes: {_gql_str_list(hashcodes)}}}]'
            )
            gql = f"mutation {{ submitStringsByFilter(filters: {inline_filters}) {{ success operationId }} }}"
            r = requests.post(url, json={"query": gql}, headers=headers, timeout=30)
            r.raise_for_status()
            resp = r.json()
            data = (resp.get("data") or {}).get("submitStringsByFilter") or {}
            if data.get("success"):
                published.append(locale_id)
            else:
                errs = resp.get("errors")
                print(f"    {locale_id}: submit failed — {errs}")
        except Exception as e:
            print(f"    {locale_id}: submit error — {e}")
    return published


def get_publishable_locales_by_file(project_id, file_uri):
    """Return locale IDs that have translated (but not yet fully published) strings for a file."""
    exact_uri = _resolve_file_uri(project_id, file_uri)
    r = requests.get(
        f"https://api.smartling.com/files-api/v2/projects/{project_id}/file/status",
        headers={"Authorization": f"Bearer {smartling_token()}"},
        params={"fileUri": exact_uri},
        timeout=30,
    )
    r.raise_for_status()
    result = []
    for item in r.json()["response"]["data"].get("items", []):
        authorized = item.get("authorizedStringCount", 0)
        completed = item.get("completedStringCount", 0)
        total = item.get("totalStringCount", 0) or (authorized + completed)
        if authorized > 0 and completed < total:
            # Has strings in workflow — check if any have real translated content
            loc = item["localeId"]
            r2 = requests.get(
                f"https://api.smartling.com/strings-api/v2/projects/{project_id}/translations",
                headers={"Authorization": f"Bearer {smartling_token()}"},
                params={"targetLocaleId": loc, "fileUri": exact_uri, "limit": 20},
                timeout=30,
            )
            if r2.ok:
                items = r2.json()["response"]["data"].get("items", [])
                has_real = any(
                    t.get("translations") and
                    t["translations"][0].get("translation") not in (None, "", t.get("parsedStringText"))
                    for t in items
                )
                if has_real:
                    result.append(loc)
    return result


def publish_locales_for_strings(project_id, string_uids, locale_ids, file_uri=None):
    """
    Publish in-progress translations for non-job tasks (DEALER/EMAIL).
    string_uids are the hashcodes to submit. Returns locale_ids that were published.
    """
    return submit_strings_to_published(project_id, locale_ids, string_uids)


# ── Main ──────────────────────────────────────────────────────────────────────

def send_slack_report(rows):
    """Send a published-languages report to Sanne and Yuri on Slack."""
    today = date.today().strftime("%Y-%m-%d")
    lines = [
        "**ETAgent — Languages Published Report**",
        "",
        "| Monday Task | Languages Published | Date |",
        "|---|---|---|",
    ]
    for name, subitem_id, langs in rows:
        link = f"https://wix.monday.com/boards/9991673115/pulses/{subitem_id}"
        lang_str = ", ".join(langs)
        lines.append(f"| [{name}]({link}) | {lang_str} | {today} |")
    message = "\n".join(lines)

    env = load_env()
    slack_token = env.get("SLACK_BOT_TOKEN", "")
    if not slack_token:
        print("    No SLACK_BOT_TOKEN in .env — skipping Slack report")
        return

    for recipient_id, name in [(SANNE_SLACK_ID, "Sanne"), (YURI_SLACK_ID, "Yuri"), (EINAT_SLACK_ID, "Einat")]:
        try:
            r = requests.post(
                "https://slack.com/api/chat.postMessage",
                json={"channel": recipient_id, "text": message, "mrkdwn": True},
                headers={"Authorization": f"Bearer {slack_token}", "Content-Type": "application/json"},
                timeout=15,
            )
            resp = r.json()
            if resp.get("ok"):
                print(f"    Slack report sent to {name}")
            else:
                print(f"    Slack report to {name} failed: {resp.get('error')}")
        except Exception as e:
            print(f"    Slack report to {name} error: {e}")


def send_in_progress_report(rows):
    """Send a held-back-languages report (YELLOW/RED default rule) to Sanne, Einat, and Yuri."""
    today = date.today().strftime("%Y-%m-%d")
    lines = [
        "**ETAgent — Languages In Progress Report**",
        "",
        "| Monday Task | Report | Date |",
        "|---|---|---|",
    ]
    for name, subitem_id, langs in rows:
        link = f"https://wix.monday.com/boards/9991673115/pulses/{subitem_id}"
        report_text = f"Languages in progress: {', '.join(langs)}"
        lines.append(f"| [{name}]({link}) | {report_text} | {today} |")
    message = "\n".join(lines)

    env = load_env()
    slack_token = env.get("SLACK_BOT_TOKEN", "")
    if not slack_token:
        print("    No SLACK_BOT_TOKEN in .env — skipping Slack report")
        return

    for recipient_id, name in [(SANNE_SLACK_ID, "Sanne"), (YURI_SLACK_ID, "Yuri"), (EINAT_SLACK_ID, "Einat")]:
        try:
            r = requests.post(
                "https://slack.com/api/chat.postMessage",
                json={"channel": recipient_id, "text": message, "mrkdwn": True},
                headers={"Authorization": f"Bearer {slack_token}", "Content-Type": "application/json"},
                timeout=15,
            )
            resp = r.json()
            if resp.get("ok"):
                print(f"    In-progress report sent to {name}")
            else:
                print(f"    In-progress report to {name} failed: {resp.get('error')}")
        except Exception as e:
            print(f"    In-progress report to {name} error: {e}")


def main(dry_run=False):
    subitems = get_subitems_overdue()
    report_rows = []
    in_progress_rows = []  # YELLOW / RED-default: held back, reported but not published
    dry_run_actions = []  # track tasks that would be published or reported in dry run

    if not subitems:
        print("Nothing to do.")
        return

    if dry_run:
        print(f"Dry run — {len(subitems)} overdue task(s) found, checking what needs publishing:\n")

    smartling_token()  # authenticate early

    locale_to_lang = {}
    for lang, locs in LANG_TO_LOCALES.items():
        for loc in locs:
            locale_to_lang[loc] = lang

    for sub in subitems:
        name = sub["subitem_name"]

        # Get Smartling URL
        tl_cv = sub["cv_map"].get(TASK_LINK_COL) or {}
        task_link_url = None
        if tl_cv.get("value"):
            try:
                task_link_url = json.loads(tl_cv["value"]).get("url")
            except Exception:
                pass
        if not task_link_url:
            task_link_url = tl_cv.get("text") or ""

        if "dashboard.smartling.com" not in task_link_url:
            print(f"[debug] skip '{name}': no Smartling URL")
            continue  # no Smartling link — skip silently

        project_id, job_id, tags, keys, file_uris = parse_smartling_url(task_link_url)
        print(f"[debug] '{name}': project={project_id} job={job_id} tags={tags} keys={keys} file_uris={file_uris}")
        if not project_id:
            print(f"[debug] skip '{name}': could not parse project_id from URL")
            continue

        # Resolve string UIDs
        string_uids = []
        if job_id:
            string_uids = get_string_uids_by_job(project_id, job_id)
        elif tags:
            for tag in tags:
                string_uids.extend(get_string_uids_by_tag(project_id, tag))
        elif file_uris:
            for furi in file_uris:
                string_uids.extend(get_string_uids_by_file_uri(project_id, furi))
            if not string_uids and keys:
                # file URI lookup failed, try key-based lookup as fallback
                for key in keys:
                    string_uids.extend(get_string_uids_by_key(project_id, key))
        elif keys:
            for key in keys:
                string_uids.extend(get_string_uids_by_key(project_id, key))
        print(f"[debug] '{name}': {len(string_uids)} string UIDs, in_progress will be checked next")

        project_locale_ids = get_project_locale_ids(project_id)

        if not string_uids and not job_id:
            # No way to identify strings — just mark done
            if dry_run:
                print(f"• {name}\n  → Mark as Done (no Smartling strings found)")
            else:
                set_task_status_done(sub["subitem_id"], sub["board_id"])
            continue

        # Determine which locale IDs need publishing
        if job_id:
            try:
                inprogress_locale_ids = get_inprogress_locale_ids_for_job(project_id, job_id)
            except Exception as e:
                inprogress_locale_ids = []
                print(f"[debug] could not fetch job progress: {e}")
        elif string_uids and file_uris:
            inprogress_locale_ids = get_publishable_locales_by_file(project_id, file_uris[0])
        else:
            inprogress_locale_ids = []

        inprogress_lang_names = sorted({locale_to_lang.get(l, l) for l in inprogress_locale_ids})

        content_score = get_content_score(sub["cv_map"])
        is_red_exception = content_score == "red" and has_red_exception_prefix(name)
        should_publish = content_score == "green" or is_red_exception
        if content_score not in ("green", "yellow", "red"):
            print(f"[debug] '{name}': unrecognized content score '{content_score}' — defaulting to hold-and-report rule")

        if dry_run:
            if not inprogress_lang_names:
                print(f"• {name}\n  → Mark as Done (all strings already published)")
            elif should_publish:
                dry_run_actions.append(name)
                reason = "GREEN" if content_score == "green" else "RED exception ([Dev Center]/[Email])"
                report_note = "" if content_score == "green" else " + send standard published-languages report"
                print(f"• {name}\n  → Publish ({reason}): {', '.join(inprogress_lang_names)}{report_note}")
            else:
                dry_run_actions.append(name)
                print(f"• {name}\n  → Hold publish ({content_score.upper() or 'UNSCORED'}) "
                      f"+ report: Languages in progress: {', '.join(inprogress_lang_names)}")
        else:
            if should_publish:
                published_locales = []
                if job_id and inprogress_locale_ids:
                    try:
                        job_hashcodes = get_job_hashcodes(project_id, job_id)
                    except Exception as e:
                        job_hashcodes = []
                        print(f"    Could not fetch job hashcodes: {e}")
                    published_locales = submit_strings_to_published(
                        project_id, inprogress_locale_ids, job_hashcodes
                    )
                elif string_uids and inprogress_locale_ids:
                    published_locales = publish_locales_for_strings(
                        project_id, string_uids, inprogress_locale_ids,
                        file_uri=file_uris[0] if file_uris else None
                    )

                if published_locales and content_score != "green":
                    published_lang_names = sorted({locale_to_lang.get(loc, loc) for loc in published_locales})
                    silent_langs = {"VI", "HI", "ID"}
                    report_lang_names = [l for l in published_lang_names if l not in silent_langs]
                    if report_lang_names:
                        post_monday_comment(sub["subitem_id"], report_lang_names)
                        report_rows.append((name, sub["subitem_id"], report_lang_names))
                # GREEN publishes silently — no report to Sanne/Einat/Yuri.
            elif inprogress_lang_names:
                post_languages_in_progress_comment(sub["subitem_id"], inprogress_lang_names)
                in_progress_rows.append((name, sub["subitem_id"], inprogress_lang_names))

            set_task_status_done(sub["subitem_id"], sub["board_id"])

    if dry_run:
        if not dry_run_actions:
            print("\nNo action needed — all tasks are already up to date.")
    else:
        if report_rows:
            send_slack_report(report_rows)
        if in_progress_rows:
            send_in_progress_report(in_progress_rows)

    print("\nDone.")


if __name__ == "__main__":
    dry_run = "--dry-run" in sys.argv
    main(dry_run=dry_run)
