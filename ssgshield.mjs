import { cleanHtml, list, object, record, safeUrl, scrubKeys } from "./policy.mjs";
import { releaseReport } from "./release.mjs";
import { launch } from "./cli.mjs";

const MARK_RE = /\{\{<\s*(\/)([a-zA-Z][a-zA-Z0-9_-]*)([^>]*?)\s*>\}\}|\{\{<\s*([a-zA-Z][a-zA-Z0-9_-]*)([^>]*?)(\/?)\s*>\}\}/g;
const FIGURE_ARGS_RE = /^\s*(?:"([^"]*)")(?:\s+(?:"([^"]*)"))?\s*$/;
const MAX_DEPTH = 8;
const MAX_MARKS = 128;

// Expand layout shortcodes before HTML sanitization.
// note/quote become blockquotes; figure becomes figure>img+figcaption.
// Unknown, mismatched, unsafe or over-quota marks are refused and dropped.
function expandShortcodes(body) {
  const stack = [];
  const parts = [];
  let refused = 0;
  let marks = 0;
  let index = 0;
  let match;
  MARK_RE.lastIndex = 0;
  while ((match = MARK_RE.exec(body))) {
    parts.push(body.slice(index, match.index));
    index = match.index + match[0].length;
    let slash;
    let name;
    let rest;
    let selfClose;
    if (match[1] !== undefined) {
      slash = true;
      name = match[2].toLowerCase();
      rest = match[3];
      selfClose = false;
    } else {
      slash = false;
      name = match[4].toLowerCase();
      rest = match[5];
      selfClose = match[6] === "/";
    }
    if (marks >= MAX_MARKS) {
      refused++;
      continue;
    }
    marks++;
    if (name === "note" || name === "quote") {
      if (slash) {
        if (stack[stack.length - 1] !== name) {
          refused++;
          continue;
        }
        stack.pop();
        parts.push("</blockquote>");
      } else if (rest.trim() !== "") {
        refused++;
      } else if (stack.length >= MAX_DEPTH) {
        refused++;
      } else {
        stack.push(name);
        parts.push("<blockquote>");
      }
      continue;
    }
    if (name === "figure") {
      if (slash || !selfClose) {
        refused++;
        continue;
      }
      const args = FIGURE_ARGS_RE.exec(rest);
      if (!args || args[1] === undefined || !args[1] || !safeUrl(args[1], true)) {
        refused++;
        continue;
      }
      const src = args[1];
      const caption = args[2] ?? "";
      const escapeText = (value) => value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      const escapeAttr = (value) => escapeText(value).replace(/"/g, "&quot;");
      parts.push('<figure><img src="' + escapeAttr(src) + '"' +
        (caption ? ' alt="' + escapeAttr(caption) + '">' : ">") +
        (caption ? "<figcaption>" + escapeText(caption) + "</figcaption>" : "") + "</figure>");
      continue;
    }
    refused++;
  }
  parts.push(body.slice(index));
  if (stack.length) refused += stack.length;
  return { markup: parts.join(""), refused };
}

function clean(raw) {
  const config = object(raw);
  const report = {
    ok: true, config, blocked_urls: 0, blocked_shortcodes: 0,
    sanitized_fields: 0, removed_keys: 0,
  };
  scrubKeys(config, report);
  const violations = new Set();
  for (const [index, article] of list(config.articles).entries()) {
    if (!record(article)) continue;
    const owner = typeof article.slug === "string" ? article.slug : String(index);
    const frontmatter = object(article.frontmatter);
    for (const field of ["canonical", "cover", "embed"]) {
      if (!Object.hasOwn(frontmatter, field) || safeUrl(frontmatter[field], field === "cover")) continue;
      delete frontmatter[field];
      report.blocked_urls++;
      violations.add("article:" + owner + ":" + field);
    }
    for (const [target, field] of [[frontmatter, "summary"], [article, "body"]]) {
      if (!Object.hasOwn(target, field)) continue;
      const original = target[field];
      if (typeof original !== "string") {
        target[field] = "";
        report.sanitized_fields++;
        violations.add("article:" + owner + ":" + field);
        continue;
      }
      const expanded = expandShortcodes(original);
      const markup = cleanHtml(expanded.markup);
      if (expanded.refused) {
        report.blocked_shortcodes += expanded.refused;
        violations.add("article:" + owner + ":" + field + ":shortcode");
      }
      if (original !== markup) {
        target[field] = markup;
        report.sanitized_fields++;
        violations.add("article:" + owner + ":" + field);
      }
    }
  }
  report.site_violations = [...violations].sort();
  return report;
}

const audit = (root) => releaseReport(root, "site-release.json",
  [["pages", "page", true], ["assets", "asset", false], ["layouts", "layout", false]]);

launch("ssgshield", clean, audit, {
  manifest: "site-release.json",
  entryGroup: "pages",
  assetGroup: "assets",
  assetPrefix: "asset:",
  sample(index) {
    return {
      slug: "article-" + index,
      frontmatter: {
        title: "Field Notes",
        canonical: index % 8 ? "https://notes.example.test/field/" + index : "http://notes.example.test/draft",
        cover: "/images/field.png",
        summary: "<p>Field notes &amp; photos</p>",
      },
      body: '{{< note >}}<p>Published</p>{{< /note >}}<!-- draft --!>',
      annotations: { series: ["field", "archive"] },
    };
  },
  input: (articles) => ({ articles }),
  accepted: (report) => report.config.articles.length - report.blocked_urls,
});
