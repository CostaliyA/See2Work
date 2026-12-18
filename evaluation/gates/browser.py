"""Render a local web page and optionally record explicit offline interactions."""

import argparse
import json
import mimetypes
from contextlib import closing
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from playwright.sync_api import Error, sync_playwright


ACTION_TIMEOUT_MS = 3000
MAX_CASES = 8
MAX_VISIBLE_RECORDS = 200
APP_ORIGIN = "http://see2work.invalid"
MAX_APP_RESOURCE_BYTES = 64 * 1024**2


def required_string(value):
    return isinstance(value, str) and bool(value.strip())


def parse_interactions(raw):
    plan = json.loads(raw)
    if not isinstance(plan, dict) or set(plan) - {
        "record_selector", "record_key_attribute", "cases", "settle_ms"
    }:
        raise ValueError("invalid interaction plan fields")
    if not required_string(plan.get("record_selector")):
        raise ValueError("interaction plan needs a record selector")
    if "record_key_attribute" in plan and not required_string(plan["record_key_attribute"]):
        raise ValueError("record key attribute must be a non-empty string")
    settle_ms = plan.get("settle_ms", 250)
    if type(settle_ms) is not int or not 0 <= settle_ms <= ACTION_TIMEOUT_MS:
        raise ValueError("settle_ms must be an integer between 0 and 3000")
    cases = plan.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CASES:
        raise ValueError("interaction plan needs one to eight cases")
    case_ids = set()
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"id", "control"}:
            raise ValueError("each case needs an id and a control")
        case_id = case["id"]
        if not required_string(case_id) or case_id in case_ids:
            raise ValueError("case IDs must be non-empty and unique")
        case_ids.add(case_id)
        control = case["control"]
        if not isinstance(control, dict) or set(control) not in ({"selector"}, {"role", "name"}):
            raise ValueError("each control needs a selector or an accessible role and name")
        if not all(required_string(value) for value in control.values()):
            raise ValueError("control fields must be non-empty strings")
    return plan, settle_ms


def visible_records(page, selector, key_attribute):
    records = page.locator(selector).filter(visible=True)
    if records.count() > MAX_VISIBLE_RECORDS:
        raise ValueError("visible records exceed observation limit")
    items = records.evaluate_all(
        """(nodes, attribute) => nodes.filter(node => node.checkVisibility({
            opacityProperty: true, visibilityProperty: true
        })).map(node => {
            const text = node.innerText?.trim() || '';
            return {key: attribute ? node.getAttribute(attribute) : text, text: text.slice(0, 600)};
        })""",
        key_attribute,
    )
    keys = [item["key"] for item in items]
    if not all(required_string(key) and len(key) <= 600 for key in keys):
        raise ValueError("a visible record has no usable key")
    if len(set(keys)) != len(keys):
        raise ValueError("visible record keys are not unique")
    return items


def observe_interactions(new_page, artifact_url, raw):
    try:
        plan, settle_ms = parse_interactions(raw)
    except ValueError as error:
        return {"status": "blocked", "reason": str(error), "cases": []}

    results = []
    for case in plan["cases"]:
        result = {**case, "status": "blocked", "action_performed": False}
        results.append(result)
        try:
            with closing(new_page()) as page:
                page.goto(artifact_url, wait_until="load", timeout=ACTION_TIMEOUT_MS)
                if urlsplit(page.url)[:3] != urlsplit(artifact_url)[:3]:
                    raise ValueError("could not open the configured local page")
                control = case["control"]
                target = (
                    page.locator(control["selector"])
                    if "selector" in control
                    else page.get_by_role(control["role"], name=control["name"], exact=True)
                ).filter(visible=True)
                target.first.wait_for(state="visible", timeout=ACTION_TIMEOUT_MS)
                if target.count() != 1:
                    raise ValueError("control locator did not match exactly one visible element")
                result["before"] = visible_records(
                    page, plan["record_selector"], plan.get("record_key_attribute")
                )
                target.click(timeout=ACTION_TIMEOUT_MS)
                result["action_performed"] = True
                page.wait_for_timeout(settle_ms)
                if urlsplit(page.url)[:3] != urlsplit(artifact_url)[:3]:
                    raise ValueError("click moved away from the configured local page")
                result["after"] = visible_records(
                    page, plan["record_selector"], plan.get("record_key_attribute")
                )
                result["status"] = "observed"
        except (Error, ValueError) as error:
            result["reason"] = str(error).split("\n", 1)[0][:300]

    observation = {
        "status": "observed",
        "record_selector": plan["record_selector"],
        "record_key_attribute": plan.get("record_key_attribute"),
        "settle_ms": settle_ms,
        "cases": results,
    }
    if any(case["status"] == "blocked" for case in results):
        observation.update(status="blocked", reason="an interaction could not be observed")
    elif not any(case["before"] or case["after"] for case in results):
        observation.update(status="blocked", reason="no visible records matched across the cases")
    return observation


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("artifact", type=Path)
parser.add_argument("out", type=Path)
parser.add_argument("--interactions", help="JSON interaction plan for explicit offline clicks")
parser.add_argument("--local-root", type=Path, help="serve files from this app root without a socket")
args = parser.parse_args()
artifact = args.artifact.resolve()
local_root = args.local_root.resolve() if args.local_root else None
if local_root and not artifact.is_relative_to(local_root):
    parser.error("page is outside the browser application root")
artifact_url = (
    APP_ORIGIN + "/" + quote(artifact.relative_to(local_root).as_posix())
    if local_root else artifact.as_uri()
)
out = args.out
out.mkdir(parents=True, exist_ok=True)
IMAGES = """(xs)=>xs.filter(x=>!x.complete||!x.naturalWidth).map(x=>x.currentSrc||x.getAttribute("src")||"")"""
with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True, args=["--disable-dev-shm-usage"])
    requests = []
    errors = []
    failed_local_assets = {}
    oversize_resources = []

    def resource_failed(request):
        if request.url.startswith("file:") and request.resource_type in {"script", "stylesheet"}:
            failed_local_assets[request.url] = request.failure

    def block_network(route):
        requests.append(route.request.url)
        route.abort()

    def serve_application(route):
        url = urlsplit(route.request.url)
        if (url.scheme, url.netloc) != ("http", "see2work.invalid"):
            block_network(route)
            return
        if route.request.method not in ("GET", "HEAD"):
            route.fulfill(status=405, body="")
            return
        relative = unquote(url.path).lstrip("/")
        if "\x00" in relative or "\\" in relative:
            route.fulfill(status=404, body="")
            return
        path = (local_root / relative).resolve()
        if path.is_relative_to(local_root) and path.is_dir():
            path = (path / "index.html").resolve()
        if not path.is_relative_to(local_root) or not path.is_file():
            route.fulfill(status=404, body="")
            return
        if path.stat().st_size > MAX_APP_RESOURCE_BYTES:
            oversize_resources.append(path.relative_to(local_root).as_posix())
            route.fulfill(status=413, body="")
            return
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if route.request.method == "HEAD":
            route.fulfill(status=200, content_type=content_type, body="")
        else:
            route.fulfill(status=200, content_type=content_type, path=path)

    def local_response(response):
        if (
            response.url.startswith(APP_ORIGIN + "/")
            and response.status >= 400
            and response.request.resource_type in {"script", "stylesheet"}
        ):
            failed_local_assets[response.url] = f"HTTP {response.status}"

    def new_page():
        page = browser.new_page(
            viewport={"width": 1440, "height": 1000},
            offline=args.interactions is not None and not local_root,
            service_workers="block",
        )
        if local_root:
            page.context.route("**/*", serve_application)
            page.context.route_web_socket("**/*", lambda route: route.close())
            page.on("response", local_response)
        else:
            page.context.route("http://**/*", block_network)
            page.context.route("https://**/*", block_network)
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("requestfailed", resource_failed)
        return page

    page = new_page()
    page.goto(artifact_url, wait_until="load")
    # Lazy images only load near the viewport; load them so the full-page screenshot is complete.
    page.evaluate('document.querySelectorAll("img[loading=lazy]").forEach(x=>{x.loading="eager"})')
    page.evaluate("window.scrollTo(0,document.body.scrollHeight)")
    page.wait_for_timeout(500)
    page.evaluate("window.scrollTo(0,0)")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)
    page.screenshot(path=str(out / "initial.png"), full_page=True)
    unloaded = page.locator("img").evaluate_all(IMAGES)
    # Remote images cannot load without network access; report them without failing the page.
    remote = [
        x for x in unloaded
        if x.startswith(("http://", "https://")) and not (local_root and x.startswith(APP_ORIGIN + "/"))
    ]
    result = {
        "images": ["initial.png"],
        "page_errors": errors,
        "blocked_network_requests": requests,
        "missing_images": [x for x in unloaded if x not in remote],
        "failed_local_assets": failed_local_assets,
        "remote_images": remote,
        "text": page.locator("body").inner_text(),
        "method": "initial page render; no clicks, edits, navigation tests or other business actions",
    }
    if args.interactions is not None:
        result["interactions"] = observe_interactions(new_page, artifact_url, args.interactions)
    if local_root:
        result["oversize_resources"] = oversize_resources
    (out / "browser.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    browser.close()
