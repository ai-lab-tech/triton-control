const CPU = /^((0|[1-9][0-9]*)(\.[0-9]{1,3})?|[1-9][0-9]*m)$/;
const MEMORY = /^([1-9][0-9]*)(Ki|Mi|Gi|Ti|k|M|G|T)?$/;

function cpuMillis(text) {
  if (text.length > 20 || !CPU.test(text)) return;
  if (text.endsWith("m")) return BigInt(text.slice(0, -1));
  const [whole, fraction = ""] = text.split(".");
  return BigInt(whole) * 1000n + BigInt(fraction.padEnd(3, "0"));
}

function memoryBytes(text) {
  const match = text.length <= 24 && MEMORY.exec(text);
  if (!match) return;
  const factors = {Ki: 1024n, Mi: 1024n**2n, Gi: 1024n**3n, Ti: 1024n**4n,
    k: 1000n, M: 1000n**2n, G: 1000n**3n, T: 1000n**4n};
  return BigInt(match[1]) * (factors[match[2]] ?? 1n);
}

async function productionResources(window, defaults) {
  const limits = {}, requests = {};
  const ask = (prompt, value, validateInput) => window.showInputBox({
    title: "Production resources per replica", prompt, value, validateInput, ignoreFocusOut: true,
  });
  for (const [key, label, initial, quantity] of [
    ["cpu", "CPU", "1", cpuMillis], ["memory", "RAM", "1Gi", memoryBytes],
  ]) {
    const limit = await ask(label + " limit", defaults?.limits[key] ?? initial, text =>
      quantity(text) > 0n ? undefined : "Enter a positive " + label + " quantity.");
    if (limit === undefined) return;
    limits[key] = limit;
    const existing = defaults?.requests[key];
    const suggested = existing && quantity(existing) <= quantity(limit) ? existing : limit;
    const request = await ask(label + " request", suggested, text => {
      const amount = quantity(text);
      if (!(amount > 0n)) return "Enter a positive " + label + " quantity.";
      if (amount > quantity(limit)) return label + " request must be at most " + limit + ".";
    });
    if (request === undefined) return;
    requests[key] = request;
  }
  const gpu = await ask("Number of GPUs (0 for CPU only)", String(defaults?.gpuCount ?? 0), text =>
    /^(0|[1-9][0-9]*)$/.test(text) && Number(text) <= 1000000 ? undefined : "Enter a whole number between 0 and 1000000.");
  if (gpu !== undefined) return {requests, limits, gpuCount: Number(gpu)};
}

function sameResources(a, b) {
  return ["requests", "limits"].every(group => a[group].cpu === b[group].cpu && a[group].memory === b[group].memory)
    && a.gpuCount === b.gpuCount;
}

module.exports = { productionResources, sameResources };
