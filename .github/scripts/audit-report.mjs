#!/usr/bin/env node
// Riepilogo leggibile di `npm audit --json`.
//
// La issue di audit deve dire quali pacchetti sono coinvolti: il link al run
// costringe a leggere i log per capire se e' cambiato qualcosa dal mese prima.
import { readFileSync } from "node:fs";

const [, , app, file] = process.argv;
if (!app || !file) {
  console.error("uso: audit-report.mjs <app> <audit.json>");
  process.exit(2);
}

let data;
try {
  data = JSON.parse(readFileSync(file, "utf8"));
} catch (error) {
  console.log(`### ${app}\n\nReport non leggibile: ${error.message}\n`);
  process.exit(0);
}

if (data?.error || !data?.metadata?.vulnerabilities) {
  console.log(`### ${app}\n\nAudit non eseguibile: ${data?.error?.summary ?? data?.error?.code ?? "metadata assenti"}\n`);
  process.exit(0);
}

let lock = null;
try {
  lock = JSON.parse(readFileSync("package-lock.json", "utf8"));
} catch {
  lock = null;
}

const counts = data?.metadata?.vulnerabilities ?? {};
const vulns = Object.values(data?.vulnerabilities ?? {}).sort(
  (a, b) => severityRank(b?.severity) - severityRank(a?.severity) || String(a?.name).localeCompare(String(b?.name)),
);

function severityRank(value) {
  return { critical: 4, high: 3, moderate: 2, low: 1, info: 0 }[value] ?? 0;
}

function compareVersions(a, b) {
  const pa = String(a).split(/[.+-]/).map((part) => Number.parseInt(part, 10) || 0);
  const pb = String(b).split(/[.+-]/).map((part) => Number.parseInt(part, 10) || 0);
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const delta = (pa[i] ?? 0) - (pb[i] ?? 0);
    if (delta !== 0) return delta;
  }
  return 0;
}

function installedVersion(name, vuln) {
  const direct = lock?.packages?.[`node_modules/${name}`]?.version;
  if (direct) return direct;
  const paths = Array.isArray(vuln?.nodes) ? vuln.nodes : [];
  for (const path of paths) {
    const version = lock?.packages?.[path]?.version;
    if (version) return version;
  }
  return null;
}

function fixLabel(fixAvailable, vuln) {
  if (fixAvailable === true) return "aggiornamento disponibile";
  if (fixAvailable && typeof fixAvailable === "object") {
    const name = fixAvailable.name ?? "dipendenza";
    const version = fixAvailable.version ? ` a ${fixAvailable.version}` : "";
    const current = installedVersion(name, vuln);
    const proposed = fixAvailable.version;
    if (current && proposed && compareVersions(proposed, current) < 0) {
      return `downgrade: ${name} a ${proposed} (installa ${current})`;
    }
    return `fix: ${name}${version}${fixAvailable.isSemVerMajor ? " (major)" : ""}`;
  }
  return "nessun fix automatico";
}

const lines = [`### ${app}`, ""];

if (!vulns.length) {
  lines.push("Nessuna advisory.", "");
} else {
  lines.push(
    `Pacchetti vulnerabili (una severita per pacchetto): ${counts.critical ?? 0} critical, ${counts.high ?? 0} high, ` +
      `${counts.moderate ?? 0} moderate, ${counts.low ?? 0} low.`,
    "",
  );
  for (const vuln of vulns) {
    const via = Array.isArray(vuln?.via) ? vuln.via : [];
    const scope = vuln?.isDirect ? "diretta" : "transitiva";
    for (const advisory of via.length ? via : [null]) {
      const title = typeof advisory === "string" ? `via ${advisory}` : advisory?.title ?? "advisory";
      const severity = advisory?.severity ?? vuln?.severity ?? "unknown";
      const link = advisory?.url ? ` ([advisory](${advisory.url}))` : "";
      lines.push(
        `- **${vuln?.name}** - ${severity}, ${scope} - ${title}${link} - ${fixLabel(vuln?.fixAvailable, vuln)}`,
      );
    }
  }
  lines.push("");
}

console.log(lines.join("\n"));
