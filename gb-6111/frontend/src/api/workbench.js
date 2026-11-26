import { request } from "./http.js";

export const api = {
  config: () => request("/workbench"),
  login: data => request("/auth/login", {method: "POST", data}),
  cases: () => request("/cases"),
  createCase: data => request("/cases", {method: "POST", data}),
  runs: () => request("/runs"),
  run: (id, signal) => request(`/runs/${id}`, {signal}),
  enqueue: (id, data) => request(`/cases/${id}/runs`, {method: "POST", data}),
  review: id => request(`/runs/${id}/review`),
  submitReview: (id, data) => request(`/runs/${id}/review`, {method: "POST", data}),
  export: id => request(`/runs/${id}/export`, {raw: true}),
  credential: caseId => request(`/cases/${caseId}/credential`, {raw: true}),
  delivery: id => request(`/runs/${id}/delivery`, {raw: true}),
  verify: body => request("/verify", {method: "POST", data: body}),
  audit: () => request("/audit", {signal: AbortSignal.timeout(5000)}),
};
