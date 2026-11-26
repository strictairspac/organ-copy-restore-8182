import { api } from "../api/workbench.js";
import { errorText, field } from "../components/common/fields.js";
import { empty, pageHeading, section } from "../components/common/panel.js";
import { resultTable, table } from "../components/common/table.js";
import { submit } from "../hooks/submit.js";
import { el } from "../utils/dom.js";
import { cell, download, time } from "../utils/format.js";

function reviewForm(id, saved) {
  const form = el("form", {id: "review-form"},
    field("复核意见", el("textarea", {name: "note", required: true, minlength: 3, maxlength: 500, rows: 3})),
    errorText(), el("button", {type: "submit"}, "签署复核"));
  submit(form, async values => saved(await api.submitReview(id, {note: values.get("note")})));
  return form;
}

function signature(review) {
  return el("div", {"data-testid": "reviewed", class: "signature"},
    el("strong", {}, `已签署 · ${review.actor}`), el("p", {}, review.note), el("time", {}, time(review.created_at)));
}

function downloadButton(getResponse, filename, label) {
  const issue = errorText();
  const button = el("button", {type: "button", onclick: async () => {
    button.disabled = true;
    issue.textContent = "";
    try {
      await download(await getResponse(), filename);
    } catch (error) {
      issue.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  }}, label);
  return el("div", {class: "stack"}, el("div", {class: "button-row"}, button), issue);
}

function offlineForm(credential, delivery, designated) {
  const initial = value => (value ? JSON.stringify(value, null, 2) : "");
  const form = el("form", {id: "offline-form"},
    field("交卷包 JSON", el("textarea", {name: "package", rows: 6, spellcheck: "false", required: true}, initial(delivery)),
      "可直接粘贴由本批次下载的交卷包。"),
    field("核验凭据 JSON", el("textarea", {name: "credential", rows: 6, spellcheck: "false", required: true}, initial(credential)),
      "凭据由巡修组单独交给馆方；这里粘贴只用于本机核对，不会回传源卷。"),
    errorText(), el("button", {type: "submit"}, "离线核对"));
  const outcome = el("div", {"data-testid": "offline-result"});
  submit(form, async values => {
    const [packageJson, credentialJson] = ["package", "credential"].map(key => {
      try {
        return JSON.parse(values.get(key));
      } catch {
        throw new Error(`${key === "package" ? "交卷包" : "核验凭据"} JSON 无法解析`);
      }
    });
    const report = await api.verify({package: packageJson, credential: credentialJson, designated});
    outcome.replaceChildren(verdictBlock(report));
  });
  return el("div", {class: "stack"}, form, outcome);
}

function verdictBlock(report) {
  return el("div", {class: `verdict verdict-${report.accepted ? "pass" : "reject"}`, "data-verdict": report.verdict},
    el("strong", {class: "verdict-title"}, report.verdict),
    el("p", {}, report.summary),
    report.issues.length ? table(["问题", "维修单", "说明"],
      report.issues.map(issue => [issue.label, issue.visit_id || "—", issue.detail]), "拒收明细") : null);
}

export async function evidencePage(config, user, route) {
  const runs = (await api.runs()).filter(item => item.status === "done");
  const run = route.id ? await api.run(route.id) : runs[0];
  if (!run?.result) return el("div", {class: "page"},
    pageHeading(config.modules[3], null), empty("成功执行一个批次后可以查看、签核和下载证据。"),
    el("a", {href: "#runs"}, config.modules[2]));

  const review = await api.review(run.id);
  const rejected = run.result.verdict === "拒收";
  const signing = el("div", {});
  signing.append(review ? signature(review) : rejected ?
    empty("交卷核验拒收，不能签署复核；修正交卷后重新提交。") : user.role === "reviewer" ?
    reviewForm(run.id, data => signing.replaceChildren(signature(data))) : empty("待复核员签署。"));
  const options = el("select", {"aria-label": "选择已完成的批次", onchange: event => {
    location.hash = `evidence/${event.target.value}`;
  }}, runs.map(item => el("option", {value: item.id, selected: item.id === run.id}, `#${item.id} ${item.case_title}`)));

  const verification = run.result.verification;
  const prefill = async getter => {
    try {
      return await (await getter()).json();
    } catch {
      return null;
    }
  };
  const [delivery, credential] = await Promise.all([
    prefill(() => api.delivery(run.id)),
    prefill(() => api.credential(run.case_id)),
  ]);
  const downloads = el("div", {class: "split"},
    section("交卷与凭据", el("p", {class: "muted"}, "交卷包按馆方指定单号带出琴体、工单与测记；核验凭据彼此独立，单独交给馆方。"),
      el("div", {class: "button-row"},
        downloadButton(() => api.delivery(run.id), `delivery-${run.id}.json`, "下载交卷包"),
        downloadButton(() => api.credential(run.case_id), `credential-${run.case_id}.json`, "下载核验凭据"),
        downloadButton(() => api.export(run.id), `evidence-${run.id}.json`, "导出证明"))),
    section("离线核对", el("p", {class: "muted"}, "馆方无需源卷与网络：粘贴交卷包与凭据即可对账；漏单、漏测记、夹带或换件会指明维修单。"),
      offlineForm(credential, delivery, run.result.designated)));

  return el("div", {class: "page evidence"},
    pageHeading(config.modules[3], run.case_title),
    options,
    el("section", {class: `feature evidence-summary verdict-${run.result.verdict === "拒收" ? "reject" : "pass"}`},
      el("div", {}, el("h2", {}, "批次判定"), el("p", {"data-verdict": run.result.verdict}, run.result.summary)),
      el("details", {}, el("summary", {}, "证据摘要"), el("code", {}, run.digest))),
    el("dl", {class: "metrics"}, Object.entries(run.result.metrics).map(([label, value]) =>
      el("div", {}, el("dt", {}, label), el("dd", {}, cell(value))))),
    verification && !verification.accepted ? section("拒收明细",
      table(["问题", "维修单", "说明"], verification.issues.map(issue =>
        [issue.label, issue.visit_id || "—", issue.detail]), "拒收明细")) : null,
    section("业务结果明细", run.result.rows.length ? resultTable(run.result.rows) : empty("此批次无明细。")),
    downloads,
    section("复核签署", signing));
}
