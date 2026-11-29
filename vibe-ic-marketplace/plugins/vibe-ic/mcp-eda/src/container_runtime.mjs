import { homedir } from "node:os";
import { spawnSync } from "node:child_process";
import { dockerTempMount } from "./temp_paths.mjs";

const DEFAULT_IMAGE = "ghcr.io/vibeic/vibeic-eda:latest";
const MANAGED_LABEL = "org.vibeic.mcp-managed=true";

function runDocker(args, run = spawnSync, probe = false) {
  const result = run("docker", args, {
    encoding: "utf-8",
    ...(probe ? { timeout: 600_000 } : {}),
    env: process.env,
  });
  if (result.error || result.status !== 0) {
    const detail = result.error?.message || result.stderr || result.stdout || `exit ${result.status}`;
    throw new Error(`docker ${args[0]} failed: ${String(detail).trim()}`);
  }
  return String(result.stdout || "").trim();
}

function inspectJson(kind, ref, run) {
  const noun = kind === "container" ? ["inspect", ref] : ["image", "inspect", ref];
  return JSON.parse(runDocker(noun, run, true))[0];
}

function immutableRef(image, inspected) {
  if (image.includes("@sha256:")) return image;
  const repo = image.replace(/:[^/:]+$/, "");
  const digest = (inspected.RepoDigests || []).find(ref => ref.startsWith(`${repo}@sha256:`))
    || (inspected.RepoDigests || [])[0];
  if (!digest) throw new Error(`pulled image ${image} exposes no immutable RepoDigest`);
  return digest;
}

const COMPAT_SCRIPT = String.raw`set -euo pipefail
if [ -x /foss/tools/yosys/bin/yosys ] && [ -d /foss/pdks ]; then exit 0; fi
env_bin=$(dirname "$(command -v yosys)")
: "\${PDK_ROOT:?Nix vibeic-eda image must export PDK_ROOT}"
mkdir -p /foss/tools /foss
ln -sfn "$env_bin" /foss/tools/bin
for tool in yosys openroad iverilog verilator netgen ngspice; do
  mkdir -p "/foss/tools/$tool"
  ln -sfn "$env_bin" "/foss/tools/$tool/bin"
done
mkdir -p /foss/tools/klayout
ln -sfn "$(command -v klayout)" /foss/tools/klayout/klayout
iv_real=$(readlink -f "$(command -v iverilog)")
iv_lib=$(dirname "$(dirname "$iv_real")")/lib
if [ -d "$iv_lib" ]; then ln -sfn "$iv_lib" /foss/tools/iverilog/lib; else mkdir -p /foss/tools/iverilog/lib; fi
ln -sfn "$PDK_ROOT" /foss/pdks`;

// The resource ceilings the operator gave a container, as `docker run` flags.
// Nothing is added for a ceiling the container did not have.
function resourceCeilings(inspected) {
  const host = inspected?.HostConfig || {};
  const flags = [];
  if (host.Memory) flags.push("--memory", String(host.Memory));
  if (host.MemorySwap) flags.push("--memory-swap", String(host.MemorySwap));
  if (host.NanoCpus) flags.push("--cpus", String(host.NanoCpus / 1e9));
  if (host.CpusetCpus) flags.push("--cpuset-cpus", String(host.CpusetCpus));
  return flags;
}

export function ensureContainerRuntime({ env = process.env, run = spawnSync } = {}) {
  if (env.VIBEIC_EDA_AUTO_BOOTSTRAP !== "1") return null;

  const image = (env.VIBEIC_EDA_IMAGE || DEFAULT_IMAGE).trim();
  const container = (env.EDA_CONTAINER || env.VIBEIC_EDA_CONTAINER || "vibeic-eda").trim();
  runDocker(["pull", image], run);
  const target = inspectJson("image", image, run);
  const immutable = immutableRef(image, target);

  let current = null;
  try { current = inspectJson("container", container, run); }
  catch (error) {
    const message = error.message.toLowerCase();
    if (!message.includes("no such") && !message.includes("not found")) throw error;
  }

  const temporary = dockerTempMount(env);
  const bindings = temporary.flatMap((flag, index) => flag === "-v" ? [temporary[index + 1]] : []);
  // The container outlives this execution, whose own directories are removed
  // when it exits: keep no working directory or variable that points into them.
  const own = [env.VIBEIC_EXEC_TMP, env.VIBEIC_RUN_DIR].filter(Boolean);
  const standing = temporary.flatMap((flag, index) => index % 2 === 0
    && !own.some(directory => temporary[index + 1].includes(directory))
    ? [flag, temporary[index + 1]] : []);
  const managed = current?.Config?.Labels?.["org.vibeic.mcp-managed"] === "true";
  const needsTemporaryMount = managed && !bindings.every(binding => {
    const [source, destination] = binding.split(":");
    return (current.Mounts || []).some(
      mount => mount.Type === "bind" && mount.Source === source && mount.Destination === destination
    );
  });
  const strandedWorkdir = managed
    && (current.Config?.WorkingDir || "") !== (target.Config?.WorkingDir || "");
  let ceilings = [];
  if (current && (current.Image !== target.Id || needsTemporaryMount || strandedWorkdir)) {
    if (current.Config?.Labels?.["org.vibeic.mcp-managed"] !== "true") {
      throw new Error(
        `container ${container} uses ${current.Image}, not newest ${target.Id}; ` +
        `refusing to replace an unmanaged container`
      );
    }
    // The replacement keeps the ceilings of the container it replaces.
    ceilings = resourceCeilings(current);
    runDocker(["rm", "-f", container], run);
    current = null;
  }

  if (!current) {
    runDocker([
      "run", ...standing, ...ceilings, "-d", "--name", container, "--restart", "unless-stopped",
      "--label", MANAGED_LABEL, "-v", `${homedir()}:${homedir()}`,
      immutable, "sleep", "infinity",
    ], run);
  } else if (!current.State?.Running) {
    runDocker(["start", container], run);
  }

  // Existing runtimes may run as an unprivileged user. Only filesystem
  // initialization needs root; ordinary MCP tool exec keeps the configured user.
  runDocker(["exec", "--user", "0", container, "bash", "-lc", COMPAT_SCRIPT], run);
  env.EDA_CONTAINER = container;
  env.VIBEIC_EDA_CONTAINER = container;
  env.VIBEIC_EDA_IMAGE = immutable;
  return { container, image: immutable, imageId: target.Id };
}
