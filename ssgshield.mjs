import { cleanHtml, list, object, record, safeUrl, scrubKeys } from "./policy.mjs";
import { releaseReport } from "./release.mjs";
import { launch } from "./cli.mjs";

function expandShortcodes(body) {
  return {
    markup: body.replace(/\{\{<\s*(\/?)note\s*>\}\}/g,
      (_, close) => close ? "</blockquote>" : "<blockquote>"),
    refused: 0,
  };
}

function clean(raw) {
  const config = object(raw);
  const report = { ok: true, config, blocked_urls: 0, blocked_shortcodes: 0, sanitized_fields: 0, removed_keys: 0 };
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
      const expanded = typeof target[field] === "string"
        ? expandShortcodes(target[field]) : { markup: "", refused: 0 };
      const markup = cleanHtml(expanded.markup);
      if (expanded.refused) {
        report.blocked_shortcodes += expanded.refused;
        violations.add("article:" + owner + ":" + field + ":shortcode");
      }
      if (target[field] !== markup) {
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
