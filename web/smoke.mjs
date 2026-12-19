import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { execFile, spawn } from "node:child_process";
import { once } from "node:events";
import { chmod, copyFile, cp, mkdir, mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { chromium } from "playwright";

const root = fileURLToPath(new URL("../", import.meta.url));
const exec = promisify(execFile);
const scratch = await mkdtemp(join(tmpdir(), "audiobook-studio-browser-"));
const workspace = join(scratch, "library");
const browserLog = join(scratch, "opened-url");
const launcherBrowser = join(scratch, "test-browser");
const devBrowser = process.env.STUDIO_BROWSER;
const demo = join(root, "docs", "examples");

function offlineEnv() {
  const env = {
    ...process.env, AUDIOBOOK_WORKSPACE: workspace, BROWSER: launcherBrowser, STUDIO_SMOKE_URL_LOG: browserLog,
    PYTHONPATH: [scratch, process.env.PYTHONPATH].filter(Boolean).join(":"),
  };
  delete env.ELEVENLABS_API_KEY;
  delete env.OPENAI_API_KEY;
  return env;
}

async function waitForOrigin(process) {
  return new Promise((resolve, reject) => {
    let output = "";
    const timer = setTimeout(() => reject(new Error(`Studio did not start.\n${output}`)), 10_000);

    function inspect(chunk) {
      output += chunk;
      const origin = output.match(/Audiobook Studio is available at (http:\/\/127\.0\.0\.1:\d+)/)?.[1];
      if (origin) {
        clearTimeout(timer);
        resolve(origin);
      }
    }

    process.stdout.on("data", inspect);
    process.stderr.on("data", inspect);
    process.once("error", error => { clearTimeout(timer); reject(error); });
    process.once("exit", code => { clearTimeout(timer); reject(new Error(`Studio exited (${code}).\n${output}`)); });
  });
}

async function runLauncher(browser, launcher, args, scenario) {
  const env = offlineEnv();
  const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1440, height: 980 } });
  const child = spawn(join(root, launcher), args, { cwd: scratch, env, stdio: ["ignore", "pipe", "pipe"] });
  const stopped = once(child, "close");
  try {
    const origin = await waitForOrigin(child);
    const external = [];
    const scriptErrors = [];
    const credentialChecks = [];
    await context.route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.origin === origin) return route.continue();
      external.push(url.href);
      return route.abort();
    });
    const page = await context.newPage();
    page.on("pageerror", error => scriptErrors.push(error.message));
    page.on("response", response => {
      if (!response.url().includes("/api/v1/") || !response.headers()["content-type"]?.includes("application/json")) return;
      credentialChecks.push(response.text().then(text => !text.includes("test-key-not-for-logs"), () => true));
    });
    await page.goto(origin);
    await scenario(page);
    if (launcher.endsWith(".command")) {
      let opened;
      for (let attempt = 0; attempt < 30 && !opened; attempt += 1) {
        opened = await readFile(browserLog, "utf8").catch(() => undefined);
        if (!opened) await delay(50);
      }
      assert.equal(opened?.trim(), origin, "The macOS entry point opened its assigned loopback URL");
    }
    assert.deepEqual(external, [], "The browser workflow must stay on the launcher's loopback origin");
    assert.deepEqual(scriptErrors, []);
    assert((await Promise.all(credentialChecks)).every(Boolean), "The fake provider key must stay on the server");
    assert(!(await page.locator("body").innerText()).includes("test-key-not-for-logs"));
    console.log(`${launcher} passed the offline browser workflow`);
  } finally {
    await context.close();
    child.kill("SIGTERM");
    await stopped;
  }
}

async function addEpisode(page, id, title) {
  await page.getByRole("button", { name: "Add episode" }).click();
  await page.getByLabel("Episode title", { exact: true }).fill(title);
  await page.getByLabel("Episode ID", { exact: false }).fill(id);
  await page.getByRole("button", { name: "Create episode" }).click();
  await page.getByText(title, { exact: true }).waitFor();
}

async function addCharacter(page, id, name) {
  await page.getByRole("button", { name: "Add character" }).click();
  await page.getByLabel("Character name").fill(name);
  await page.getByLabel("Character ID", { exact: false }).fill(id);
  await page.getByRole("button", { name: "Create character" }).click();
  await page.getByText(name, { exact: true }).waitFor();
}

async function saveScript(page) {
  await page.getByRole("button", { name: "Save script", exact: true }).click();
  await page.getByText("Script saved.", { exact: true }).waitFor();
}

function sceneAt(page, position) {
  return page.getByRole("region", { name: `Scene ${position}`, exact: true });
}

async function uploadEffect(cue, file) {
  const input = cue.getByLabel("Audio file (WAV or MP3)", { exact: true });
  assert.equal(await input.isVisible(), false);
  await cue.locator("summary", { hasText: "Import sound effect audio" }).click();
  await input.waitFor();
  await input.setInputFiles(file);
}

async function verifyScriptEditor(page, manifest) {
  await addCharacter(page, "guide", "Guide");
  const configured = await readFile(manifest, "utf8");
  assert.match(configured, /emotions:\n  neutral: \{\}\n/);
  await writeFile(manifest, configured.replace("  neutral: {}\n", "  neutral: {}\n  curious: {}\n") +
    "rooms:\n  hallway:\n    impulse_response: hallway-ir\nassets:\n  hallway-ir:\n    path: hallway.wav\n");

  await page.getByRole("link", { name: "Edit script for The first chapter" }).click();
  await page.getByRole("heading", { name: "The first chapter" }).waitFor();
  await page.getByRole("button", { name: "Add scene" }).click();
  const first = sceneAt(page, 1);
  await first.getByRole("button", { name: "Add event" }).click();
  const dialogue = first.getByRole("listitem", { name: "Cue 1 · Dialogue" });
  assert(await dialogue.evaluate(element => document.activeElement === element));
  await page.getByRole("button", { name: "Save script" }).click();
  await dialogue.getByRole("alert").getByText(/should match pattern/).waitFor();
  await dialogue.getByLabel("Dialogue text").fill("Czy słyszysz echo?");
  await dialogue.getByLabel("Speaker").selectOption("guide");
  await dialogue.getByLabel("Emotion").selectOption("curious");
  await first.getByLabel("Scene room").selectOption("hallway");
  await first.getByLabel("Event type").selectOption("pause");
  await first.getByRole("button", { name: "Add event" }).click();
  assert.equal(await first.getByRole("listitem", { name: "Cue 2 · Pause" }).evaluate(
    element => getComputedStyle(element).borderTopWidth,
  ), "2px");
  await first.getByLabel("Pause (ms)").fill("0");
  await page.getByRole("button", { name: "Save script" }).click();
  await first.getByRole("listitem", { name: "Cue 2 · Pause" }).getByText(/greater than 0/).waitFor();
  await first.getByLabel("Pause (ms)").fill("750");
  await first.getByRole("button", { name: "Move cue 2 up" }).click();

  await page.getByRole("button", { name: "Add scene" }).click();
  const second = sceneAt(page, 2);
  await second.getByRole("button", { name: "Paste text" }).click();
  await second.getByLabel("Text to paste").fill("   Spróbujmy jeszcze raz.\n\nCo słyszysz?  ");
  await second.getByRole("button", { name: "Add pasted lines" }).click();
  await second.getByLabel("Event type").selectOption("environment");
  await second.getByRole("button", { name: "Add event" }).click();
  await second.getByRole("listitem", { name: "Cue 3 · Room change" }).getByLabel("Room").selectOption("hallway");
  await second.getByRole("button", { name: "Move scene 2 up" }).click();
  await saveScript(page);

  const allIds = () => page.locator(".cue-heading code").allTextContents();
  const ids = await allIds();
  assert.equal(new Set(ids).size, 5);
  await page.reload();
  await sceneAt(page, 2).getByLabel("Pause (ms)").waitFor();
  assert.deepEqual(await allIds(), ids);
  assert.equal(await sceneAt(page, 2).getByLabel("Pause (ms)").inputValue(), "750");
  assert.equal(await sceneAt(page, 2).getByLabel("Scene room").inputValue(), "hallway");
  assert.equal(await sceneAt(page, 2).getByLabel("Speaker").inputValue(), "guide");
  assert.equal(await sceneAt(page, 2).getByLabel("Emotion").inputValue(), "curious");
  await page.setViewportSize({ width: 390, height: 844 });
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  await page.setViewportSize({ width: 1440, height: 980 });

  await page.getByRole("link", { name: "Back to project" }).click();
  await page.getByRole("link", { name: "Edit script for At sunrise" }).click();
  await page.getByRole("button", { name: "Import Markdown" }).click();
  await page.getByLabel("Markdown source").fill("# Scena\n\n**Unknown:** Cześć.");
  await page.getByRole("button", { name: "Import into draft" }).click();
  await page.getByText(/Line 3.*unknown speaker/).waitFor();
  const markdown = "# Scena\n\n**Guide:** [cicho] „Mam 1,5 zł…”\n[Pauza 0,125 s]\n";
  await page.getByLabel("Markdown file").setInputFiles({
    name: "script.md", mimeType: "text/markdown", buffer: Buffer.from(markdown),
  });
  await page.getByRole("button", { name: "Import into draft" }).click();
  await page.getByText("Markdown loaded into draft.", { exact: true }).waitFor();
  assert.equal(await page.getByLabel("Dialogue text").inputValue(), "„Mam 1,5 zł…”");
  assert.equal(await page.getByLabel("Pause (ms)").inputValue(), "125");
  await saveScript(page);

  const directory = join(dirname(manifest), "episodes", "PROLOGUE");
  const script = join(directory, "production.yaml");
  const savedMarkdown = await readFile(script, "utf8");
  const digest = savedMarkdown.match(/source_sha256: ([a-f0-9]{64})/)?.[1];
  assert(digest);
  assert.equal(await readFile(join(directory, "sources", `${digest}.md`), "utf8"), markdown);
  await exec(join(root, "audiobook"), ["--project", manifest, "validate", "PROLOGUE"]);
  const plan = JSON.parse(await readFile(join(directory, "output", "plan.json"), "utf8"));
  assert.deepEqual(plan.scenes[0].events.map(event => event.id), await allIds());
  assert.equal(plan.scenes[0].events[0].origin.line, 3);

  await page.getByRole("button", { name: "Import YAML" }).click();
  await page.getByLabel("YAML source").fill("schema_version: 1\nschema_version: 2");
  await page.getByRole("button", { name: "Import into draft" }).click();
  await page.getByText(/Line 2.*duplicate key/).waitFor();
  const yaml = [
    "schema_version: 1", "episode: ELSEWHERE", "title: Script from YAML", "language: pl", "scenes:",
    "  - id: studio-scene", "    environment: studio", "    events:",
    "      - id: D001", "        type: dialogue", "        character: guide", "        emotion: neutral",
    "        text: Dobre rano!", "        gain_db: -3", "        origin: {line: 1, end_line: 1}",
    "      - id: P001", "        type: pause", "        duration_ms: 450",
  ].join("\n");
  await page.getByLabel("YAML source").fill(yaml);
  await page.getByRole("button", { name: "Import into draft" }).click();
  await page.getByText("Choose the matching Markdown source file for this YAML.", { exact: true }).waitFor();
  await page.getByLabel("Companion Markdown file").setInputFiles({
    name: "source.md", mimeType: "text/markdown", buffer: Buffer.from("**Guide:** Dobre rano!\n"),
  });
  await page.getByRole("button", { name: "Import into draft" }).click();
  await page.getByText("YAML loaded into draft.", { exact: true }).waitFor();
  assert.equal(await readFile(script, "utf8"), savedMarkdown);
  await saveScript(page);
  await page.reload();
  await page.getByLabel("Dialogue text").waitFor();
  assert.deepEqual(await allIds(), ["D001", "P001"]);
  assert.match(await readFile(script, "utf8"), /episode: PROLOGUE/);
  assert.match(await readFile(script, "utf8"), /gain_db: -3(?:\.0)?/);

  await page.getByLabel("Dialogue text").fill("Unsaved script change");
  const external = (await readFile(script, "utf8")).replace("Dobre rano!", "Edited elsewhere");
  await writeFile(script, external);
  await page.getByRole("button", { name: "Save script" }).click();
  const conflict = page.getByRole("region", { name: "Script changed on disk" });
  await conflict.getByText(/Edited elsewhere/).waitFor();
  assert.equal(await page.getByLabel("Dialogue text").inputValue(), "Unsaved script change");
  assert.equal(await readFile(script, "utf8"), external);
  await conflict.getByRole("button", { name: "Load disk version and discard draft" }).click();
  await page.getByText("Disk version loaded.", { exact: true }).waitFor();
  assert.equal(await page.getByLabel("Dialogue text").inputValue(), "Edited elsewhere");
  await page.getByLabel("Dialogue text").fill("Revised after comparison");
  await saveScript(page);
  assert.match(await readFile(script, "utf8"), /Revised after comparison/);
}

async function verifyAudioEditor(page, project, demo) {
  await page.getByRole("link", { name: "Audio demo" }).click();
  await page.getByRole("link", { name: "Edit script for Próba montażu" }).click();
  const cue = id => page.locator(`#cue-${id}`);
  const fixture = (directory, file) => join(demo, directory, file);
  const audio = page.getByRole("region", { name: "Audio audition" });
  const mp3 = join(scratch, "footsteps.MP3");
  await exec(join(root, ".venv/bin/python"), [
    "-c", "import soundfile as sf, sys; sf.write(sys.argv[2], *sf.read(sys.argv[1]), format='MP3')",
    fixture("media", "footsteps.wav"), mp3,
  ]);
  const mp3File = { name: "footsteps.MP3", mimeType: "application/octet-stream", buffer: await readFile(mp3) };

  for (const [id, file] of [["SIG01", fixture("media", "biuro_intro.wav")], ["FX01", mp3File]]) {
    await uploadEffect(cue(id), file);
    await page.getByText("Audio imported. Save the script to attach it.").waitFor();
    await saveScript(page);
  }
  for (const id of ["F001", "L001"]) {
    await cue(id).getByRole("button", { name: "Takes" }).click();
    await audio.getByLabel("Import voice WAV").setInputFiles(fixture("overrides", `${id}.wav`));
    await audio.getByText("Current take", { exact: true }).waitFor();
    await audio.getByRole("button", { name: "Close audio" }).click();
  }

  await cue("F001").getByRole("button", { name: "Takes" }).click();
  const alternateFile = await readFile(fixture("overrides", "L001.wav"));
  await audio.getByLabel("Import voice WAV").setInputFiles({
    name: "Alternate.wav", mimeType: "audio/wav", buffer: alternateFile,
  });
  const alternate = audio.getByRole("listitem").filter({ hasText: "Alternate.wav" });
  await alternate.getByRole("button", { name: "Play alone" }).click();
  await audio.getByLabel(/Take \d+ audition/).waitFor();
  await alternate.getByRole("button", { name: "In context" }).click();
  const sceneAudio = audio.getByLabel("Scene audition", { exact: true });
  await page.waitForFunction(() => Number.isFinite(document.querySelector('audio[aria-label="Scene audition"]')?.duration));
  const waveform = audio.getByRole("slider", { name: "Seek scene waveform" });
  await cue("L001").getByRole("button", { name: "Seek waveform" }).click();
  assert.equal(await waveform.evaluate(el => document.activeElement === el), true);
  await audio.getByRole("button", { name: /^F001 / }).click();
  assert.equal(await cue("F001").getAttribute("aria-current"), "true");
  assert.equal(await cue("F001").evaluate(el => document.activeElement === el), true);
  assert.equal(await sceneAudio.evaluate(el => el.currentTime), 2);

  await alternate.getByRole("button", { name: "Select take" }).click();
  await alternate.getByText("Current take", { exact: true }).waitFor();
  await audio.getByRole("button", { name: "Lock current take" }).click();
  await alternate.getByText("Selected and locked", { exact: true }).waitFor();
  await audio.getByRole("button", { name: "Unlock take" }).click();
  await alternate.getByText("Current take", { exact: true }).waitFor();
  await audio.getByRole("listitem").filter({ hasText: "F001.wav" }).getByRole("button", { name: "Select take" }).click();
  await audio.getByRole("button", { name: "Lock current take" }).click();
  await audio.getByText("Selected and locked", { exact: true }).waitFor();
  await page.reload();
  await cue("F001").getByRole("button", { name: "Takes" }).click();
  await audio.getByRole("listitem").filter({ hasText: "F001.wav" }).getByText("Selected and locked").waitFor();
  await exec(join(root, "audiobook"), ["--project", project, "render", "DEMO"]);
  const timeline = JSON.parse(await readFile(join(project, "output", "timeline.json"), "utf8"));
  assert.equal(timeline.total_frames / timeline.sample_rate, 6.5);

  await cue("FX01").locator("summary", { hasText: "Mix settings" }).click();
  const duration = cue("FX01").getByLabel("Duration (ms)");
  assert.equal(await duration.inputValue(), "1200");
  await duration.fill("600");
  await cue("FX01").getByLabel("Gain (dB)").fill("-20");
  await cue("FX01").getByLabel("Fade in (ms)").fill("25");
  await cue("FX01").getByLabel("Delay (ms)").fill("40");
  await cue("FX01").getByLabel("Anchor to cue").selectOption("F001");
  await cue("FX01").getByLabel("Anchor point").selectOption("end");
  await cue("FX01").getByLabel("Anchor offset (ms)").fill("-15");
  await saveScript(page);
  assert.match(await readFile(join(project, "production.yaml"), "utf8"), /offset_ms: -15/);
  await exec(join(root, "audiobook"), ["--project", project, "render", "DEMO"]);
  const trimmedTimeline = JSON.parse(await readFile(join(project, "output", "timeline.json"), "utf8"));
  const trimmed = trimmedTimeline.events.find(event => event.id === "FX01");
  assert.equal(trimmed.end_frame - trimmed.start_frame, 28800);
  await duration.fill("");
  await duration.blur();
  assert.equal(await duration.inputValue(), "1200");
  await saveScript(page);

  await page.getByRole("link", { name: "Back to project" }).click();
  const projectPages = page.getByRole("navigation", { name: "Project pages" });
  await projectPages.getByRole("link", { name: "Assets" }).click();
  await page.getByRole("heading", { name: "Assets", exact: true }).waitFor();
  const general = page.getByRole("region", { name: "General", exact: true });
  const episodeAssets = page.getByRole("region", { name: "Próba montażu", exact: true });
  await general.getByRole("heading", { name: "footsteps", exact: true }).waitFor();
  const asset = episodeAssets.locator("article").filter({ hasText: "FX01" }).first();
  const effectPlayer = asset.locator("audio");
  await effectPlayer.evaluate(player => player.play());
  assert.equal(await effectPlayer.evaluate(player => player.paused), false);

  await page.getByRole("button", { name: "Add asset" }).click();
  const assetForm = page.getByRole("region", { name: "New asset", exact: true });
  await assetForm.getByLabel("Audio file (WAV or MP3)", { exact: true }).setInputFiles(mp3File);
  assert.equal(await assetForm.getByLabel("Asset ID").inputValue(), "footsteps");
  await assetForm.getByRole("button", { name: "Add asset", exact: true }).click();
  await assetForm.getByRole("alert").getByText("Choose an asset ID that is not already in use.").waitFor();
  await assetForm.getByLabel("Asset ID").fill("extra-footsteps");
  await assetForm.getByLabel("Namespace").selectOption("DEMO");
  await assetForm.getByRole("button", { name: "Add asset", exact: true }).click();
  await page.getByText("Asset extra-footsteps added.", { exact: true }).waitFor();
  const newPlayer = episodeAssets.getByLabel("Play extra-footsteps", { exact: true });
  await newPlayer.evaluate(player => player.play());
  assert.equal(await effectPlayer.evaluate(player => player.paused), true);
  await page.reload();
  await episodeAssets.getByRole("heading", { name: "extra-footsteps", exact: true }).waitFor();
  await projectPages.getByRole("link", { name: "Overview" }).click();
  await page.getByRole("link", { name: "Edit script for Próba montażu" }).click();
  await cue("FX01").locator('select option[value="extra-footsteps"]').waitFor({ state: "attached" });
  await page.getByRole("link", { name: "Back to project" }).click();
  await projectPages.getByRole("link", { name: "Cast" }).click();
  await page.getByRole("heading", { name: "Cast", exact: true }).waitFor();
  const funia = page.locator("article").filter({ has: page.getByRole("heading", { name: "Funia", exact: true }) });
  await funia.getByText("Jak brzmią te kroki?", { exact: true }).waitFor();
  await funia.getByText(/Alternate\.wav/).waitFor();
  const performances = funia.locator("audio");
  assert.equal(await performances.count(), 2);
  await performances.nth(0).evaluate(player => player.play());
  await performances.nth(1).evaluate(player => player.play());
  assert.equal(await performances.nth(0).evaluate(player => player.paused), true);
  await page.reload();
  await page.getByText("Słyszę trzy.", { exact: true }).waitFor();
}

async function verifySynthesis(page, requests) {
  await page.getByRole("link", { name: "Audio demo" }).click();
  await page.getByRole("link", { name: "Edit script for Próba montażu" }).click();
  await page.locator("#cue-F001").getByRole("button", { name: "Takes" }).click();
  await page.getByRole("button", { name: "Review retake" }).click();
  const synthesis = page.getByRole("region", { name: "Speech synthesis" });
  await synthesis.getByLabel("Retake variants").fill("3");
  await synthesis.getByRole("button", { name: "Estimate retake" }).click();
  await synthesis.getByRole("alert").getByText(/Estimated 30 credits exceed/).waitFor();
  assert.equal(await readFile(requests, "utf8"), "");
  assert.equal(await synthesis.getByRole("button", { name: "Retake", exact: true }).count(), 0);

  await synthesis.getByLabel("Retake variants").fill("1");
  await synthesis.getByRole("button", { name: "Estimate retake" }).click();
  await synthesis.getByText("Episode credits remaining", { exact: true }).waitFor();
  assert.equal(await synthesis.getByText("Jak brzmią te kroki?", { exact: true }).count(), 1);
  assert.equal(await readFile(requests, "utf8"), "");
  const authorization = synthesis.getByLabel("Authorize up to (credits)");
  assert.equal(await authorization.inputValue(), "25");
  await authorization.fill("9");
  const retake = synthesis.getByRole("button", { name: "Retake", exact: true });
  assert.equal(await retake.isDisabled(), true);
  await authorization.fill("10");
  await retake.dblclick();
  await synthesis.getByText("Synthesis running…", { exact: true }).waitFor();
  await page.reload();
  const reconciliation = synthesis.getByRole("region", { name: "Reconcile outstanding synthesis" });
  await reconciliation.getByText("DEMO · F001 · Request 1").waitFor();
  await reconciliation.getByText("Estimated credits", { exact: true }).waitFor();
  await reconciliation.getByText("Reported credits", { exact: true }).waitFor();
  assert.equal(await reconciliation.getByText("10", { exact: true }).count(), 1);
  assert.equal(await reconciliation.getByText("13", { exact: true }).count(), 1);
  assert.equal(await reconciliation.getByLabel("Actual credits").inputValue(), "13");
  await reconciliation.getByLabel("Actual credits").fill("14");
  await page.locator("#cue-F001").getByRole("button", { name: "Takes" }).click();
  await page.getByRole("button", { name: "Review retake" }).click();
  await reconciliation.getByRole("button", { name: "Confirm credits" }).click();
  await synthesis.getByText("Request 1 settled at 14 credits.", { exact: true }).waitFor();
  await reconciliation.waitFor({ state: "hidden" });
  assert.equal(await readFile(requests, "utf8"), "1");
  assert.equal(await authorization.inputValue(), "11");
  await retake.click();
  await synthesis.getByText("Generated 1 take using 3 credits.", { exact: true }).waitFor();
  await reconciliation.waitFor({ state: "hidden" });
  assert.equal(await readFile(requests, "utf8"), "11");
  await page.getByRole("region", { name: "Audio audition" }).getByText(/Take \d+ · Synthesized/).first().waitFor();
}

async function verifyEffectGeneration(page, requests) {
  const cue = page.locator("#cue-FX01");
  const pause = page.getByLabel("Pause (ms)", { exact: true });
  const asset = cue.getByRole("combobox", { name: /^Asset/ });
  const description = cue.getByLabel("Sound description");
  const prompt = "A heavy wooden door closing gently";
  assert.equal(await asset.locator('option[value="waiting-effect"]').textContent(), "☐ waiting-effect · No WAV");
  await pause.fill("2200");
  await description.fill("A door closing");
  await cue.getByRole("button", { name: "Generate effect", exact: true }).click();
  const generator = page.getByRole("region", { name: "Sound effect generation" });
  await generator.getByLabel("Asset ID").fill("generated-door");
  const soundPrompt = generator.getByLabel("Sound prompt");
  assert.equal(await soundPrompt.inputValue(), "A door closing");
  await soundPrompt.fill(prompt);
  await generator.getByRole("button", { name: "Estimate effect" }).click();
  const cap = generator.getByLabel("Authorize up to (credits)");
  await cap.waitFor();
  assert.equal(await cap.inputValue(), "3");
  assert.equal(await readFile(requests, "utf8"), "11");
  const generate = generator.getByRole("button", { name: "Generate effect", exact: true });
  await cap.fill("2");
  assert.equal(await generate.isDisabled(), true);
  await cap.fill("3");
  await generate.click();
  await generator.getByText("Effect generated-door ready.", { exact: true }).waitFor();
  assert.equal(await readFile(requests, "utf8"), "111");
  await generator.locator("audio").evaluate(player => player.play());
  assert.equal(await asset.inputValue(), "generated-door");
  assert.equal(await asset.locator('option[value="generated-door"]').textContent(), "☑ generated-door · WAV available");
  assert.equal(await description.inputValue(), prompt);
  await cue.locator("summary", { hasText: "Mix settings" }).click();
  assert.equal(await cue.getByLabel("Duration (ms)").inputValue(), "1000");
  assert.equal(await pause.inputValue(), "2200");
  await page.getByRole("button", { name: "Save script" }).click();
  await page.getByText("Script saved.", { exact: true }).waitFor();
  await page.reload();
  assert.equal(await description.inputValue(), prompt);
  await cue.getByRole("button", { name: "Generate effect", exact: true }).click();
  const source = generator.getByLabel("Effect source");
  assert.equal(await source.inputValue(), "generated-door");
  assert.equal(await source.locator('option[value="generated-door"]').textContent(), "☑ generated-door · WAV available");
  await generator.getByRole("button", { name: "Estimate effect" }).click();
  await generator.getByRole("button", { name: "Use cached effect" }).click();
  await generator.getByText("Effect generated-door ready.", { exact: true }).waitFor();
  assert.equal(await readFile(requests, "utf8"), "111");
}

function buildPanel(page) {
  return page.getByRole("region", { name: "Build and release" });
}

async function renderReady(panel, action) {
  const [response] = await Promise.all([
    panel.page().waitForResponse(response => response.url().endsWith("/renders") && response.request().method() === "POST"),
    panel.getByRole("button", { name: action, exact: true }).click(),
  ]);
  assert.equal(response.status(), 202, await response.text());
  const job = await response.json();
  await panel.locator(`[data-job-id="${job.id}"]`).getByText("Ready", { exact: true }).waitFor();
}

function localUrl(page, path) {
  return new URL(path, page.url()).href;
}

function episodeApi(url) {
  const [, id, episode] = new URL(url).hash.split("/");
  return `/api/v1/projects/${id}/episodes/${episode}`;
}

async function verifyBlankBuild(page, demo) {
  await page.getByRole("main").getByRole("link", { name: "New project" }).click();
  await page.getByLabel("Project title").fill("Studio timing demo");
  await page.getByRole("button", { name: "Create project" }).click();
  await addEpisode(page, "DEMO", "Timing check");
  await addCharacter(page, "funia", "Funia");
  await addCharacter(page, "leon", "Leon");
  await page.getByRole("link", { name: "Edit script for Timing check" }).click();
  await page.getByRole("button", { name: "Add scene" }).click();
  const scene = sceneAt(page, 1);
  async function add(type, position, label) {
    await scene.getByLabel("Event type").selectOption(type);
    await scene.getByRole("button", { name: "Add event" }).click();
    return scene.getByRole("listitem", { name: `Cue ${position} · ${label}`, exact: true });
  }
  async function media(cue, file) {
    await uploadEffect(cue, join(demo, "media", file));
    await page.getByText("Audio imported. Save the script to attach it.").waitFor();
  }
  async function mix(cue, label, value) {
    const details = cue.locator("details").filter({ hasText: "Mix settings" });
    if ((await details.getAttribute("open")) === null) await details.locator("summary").click();
    await cue.getByLabel(label, { exact: true }).fill(value);
  }

  const intro = await add("sfx", 1, "Sound effect");
  await media(intro, "biuro_intro.wav");
  await mix(intro, "Duration (ms)", "2000");
  const funia = await add("dialogue", 2, "Dialogue");
  await funia.getByLabel("Speaker").selectOption("funia");
  await funia.getByLabel("Dialogue text").fill("Jak brzmią te kroki?");
  await mix(funia, "Pause after (ms)", "300");
  const fx = await add("sfx", 3, "Sound effect");
  await media(fx, "footsteps.wav");
  await fx.getByLabel("Playback").selectOption("overlay");
  await mix(fx, "Gain (dB)", "-18");
  const leon = await add("dialogue", 4, "Dialogue");
  await leon.getByLabel("Speaker").selectOption("leon");
  await leon.getByLabel("Dialogue text").fill("Słyszę trzy.");
  await mix(leon, "Delay (ms)", "400");
  const pause = await add("pause", 5, "Pause");
  await pause.getByLabel("Pause (ms)").fill("2000");
  await saveScript(page);

  const audio = page.getByRole("region", { name: "Audio audition" });
  for (const [cue, file] of [[funia, "F001.wav"], [leon, "L001.wav"]]) {
    await cue.getByRole("button", { name: "Takes" }).click();
    await audio.getByLabel("Import voice WAV").setInputFiles(join(demo, "overrides", file));
    await audio.getByText("Current take", { exact: true }).waitFor();
    await audio.getByRole("button", { name: "Close audio" }).click();
  }
  await page.reload();
  const panel = buildPanel(page);
  await renderReady(panel, "Render episode");
  const studioTimelineUrl = await panel.getByRole("link", { name: "Timeline JSON" }).getAttribute("href");
  const studioTimeline = await page.evaluate(url => fetch(url).then(response => response.json()), studioTimelineUrl);
  assert.equal(studioTimeline.total_frames, 312000);
  assert.equal(studioTimeline.sample_rate, 48000);
  assert.deepEqual(studioTimeline.events.map(event => [event.start_frame, event.end_frame, event.cursor_after_frame]), [
    [0, 96000, 96000], [96000, 144000, 158400], [158400, 216000, 158400],
    [177600, 216000, 216000], [216000, 312000, 312000],
  ]);

  const jobs = await page.evaluate(url => fetch(url).then(response => response.json()), `${episodeApi(page.url())}/renders`);
  const rawUrl = studioTimelineUrl.replace(/timeline\.json$/, "pre-master.wav");
  const raw = await page.request.get(localUrl(page, rawUrl));
  assert.equal(raw.status(), 200);
  const localPremaster = join(scratch, "studio-pre-master.wav");
  await writeFile(localPremaster, await raw.body());
  const directories = await readdir(workspace);
  const manifests = await Promise.all(directories.map(async name => {
    const path = join(workspace, name, "project.yaml");
    return [path, await readFile(path, "utf8")];
  }));
  const [manifest] = manifests.find(([, source]) => source.includes("title: Studio timing demo"));
  const cliEnv = offlineEnv();
  await exec(join(root, "audiobook"), ["--project", manifest, "build", "DEMO"], { env: cliEnv });
  const output = join(dirname(manifest), "episodes", "DEMO", "output", "build");
  assert.deepEqual(studioTimeline, JSON.parse(await readFile(join(output, "timeline.json"), "utf8")));
  await exec(join(root, ".venv", "bin", "python"), ["-c", [
    "import numpy as np, soundfile as sf, sys",
    "studio, sr = sf.read(sys.argv[1])",
    "cli, cr = sf.read(sys.argv[2])",
    "assert (sr, cr) == (48000, 48000)",
    "assert studio.shape == (312000, 2)",
    "np.testing.assert_array_equal(studio, cli)",
    "assert np.any(studio[158400:177600] != 0, axis=0).all()",
    "assert not studio[216000:].any()",
  ].join("\n"), localPremaster, join(output, "pre-master.wav")], { env: cliEnv });
  assert.equal(jobs.filter(job => job.kind === "episode").length, 1);
}

async function verifyReleaseWorkflow(page, project, demo, gate, calls) {
  await page.getByRole("link", { name: "Release demo" }).click();
  await page.getByRole("link", { name: "Edit script for Próba montażu" }).click();
  const panel = buildPanel(page);
  const result = () => panel.locator("[data-job-id]");
  await renderReady(panel, "Preview scene");
  const preview = await result().getAttribute("data-job-id");
  await renderReady(panel, "Build release candidate");
  const firstBuild = await result().getAttribute("data-job-id");
  await panel.getByRole("region", { name: "Quality control" }).getByText("LUFS").waitFor();
  assert.equal(await panel.getByRole("button", { name: "Approve mix" }).isDisabled(), true);

  const audio = page.getByRole("region", { name: "Audio audition" });
  await page.locator("#cue-F001").getByRole("button", { name: "Takes" }).click();
  await audio.getByLabel("Import voice WAV").setInputFiles({
    name: "Alternate Funia.wav", mimeType: "audio/wav", buffer: await readFile(join(demo, "overrides", "L001.wav")),
  });
  const alternate = audio.getByRole("listitem").filter({ hasText: "Alternate Funia.wav" });
  await alternate.getByRole("button", { name: "Select take" }).click();
  await alternate.getByText("Current take", { exact: true }).waitFor();
  await audio.getByRole("button", { name: "Close audio" }).click();
  await panel.getByText("Outdated render", { exact: true }).waitFor();
  await panel.getByLabel("Recent render jobs").selectOption(preview);
  await panel.getByText("Outdated render", { exact: true }).waitFor();
  await page.getByLabel("Pause (ms)", { exact: true }).fill("2250");
  await saveScript(page);

  const url = episodeApi(page.url());
  const revision = await page.evaluate(url => fetch(`${url}/script`).then(response => response.json()).then(data => data.revision), url);
  const stale = await page.request.post(localUrl(page, `${url}/renders/${firstBuild}/approve`), {
    headers: { "X-Audiobook-Studio": "1" }, data: { revision, reviewer: "Studio test", listened: true },
  });
  assert.equal(stale.status(), 409);
  assert.equal((await stale.json()).error.code, "stale_render");

  await rm(gate);
  await panel.getByRole("button", { name: "Build release candidate" }).click();
  await panel.getByRole("status").getByText("Checking media", { exact: true }).waitFor();
  const jobId = await result().getAttribute("data-job-id");
  try {
    const duplicate = await page.request.post(localUrl(page, `${url}/renders`), {
      headers: { "X-Audiobook-Studio": "1" }, data: { revision, kind: "release" },
    });
    assert.equal(duplicate.status(), 202);
    assert.equal((await duplicate.json()).id, jobId);
    await page.reload();
    await panel.getByRole("status").getByText("Checking media", { exact: true }).waitFor();
    assert.equal(await result().getAttribute("data-job-id"), jobId);
  } finally {
    await writeFile(gate, "");
  }

  await panel.getByRole("status").getByText("Ready", { exact: true }).waitFor();
  assert.equal(await readFile(calls, "utf8"), "11", "The duplicate and refresh must not start another build");
  const rendered = panel.getByLabel("Release candidate", { exact: true });
  const playerSource = await rendered.getAttribute("src");
  const audioResponse = await page.request.get(localUrl(page, playerSource), { headers: { Range: "bytes=0-31" } });
  assert.equal(audioResponse.status(), 206);
  await panel.getByLabel("Listening reviewer").fill("Studio test");
  await panel.getByLabel("Review notes").fill("Offline browser acceptance run");
  await panel.getByLabel("I reviewed the mix on headphones and a small speaker.").check();
  await panel.getByRole("button", { name: "Approve mix" }).click();
  await panel.getByRole("status").getByText("Mix approved", { exact: true }).waitFor();
  const unpublished = await page.request.get(localUrl(page, `${url}/renders/${jobId}/downloads/distribution.mp3`));
  assert.equal(unpublished.status(), 404);
  await panel.getByRole("button", { name: "Export release" }).click();
  const downloadLink = panel.getByRole("link", { name: "distribution.mp3", exact: true });
  const [download] = await Promise.all([page.waitForEvent("download"), downloadLink.click()]);
  assert.equal(download.suggestedFilename(), "distribution.mp3");
  const manifestUrl = await panel.getByRole("link", { name: "manifest.json", exact: true }).getAttribute("href");
  const packaged = await (await page.request.get(localUrl(page, manifestUrl))).json();
  assert.equal(packaged.listening_approval.reviewer, "Studio test");
  assert.equal(packaged.listening_approval.notes, "Offline browser acceptance run");
  assert.equal(packaged.usage.settled_credits, 0);
  assert.deepEqual(
    Buffer.from(await readFile(await download.path())),
    Buffer.from(await readFile(join(project, "output", packaged.build_id, "distribution.mp3"))),
  );

  const sub = await panel.getByRole("link", { name: "subtitles.srt", exact: true }).getAttribute("href");
  assert.match(await (await page.request.get(localUrl(page, sub))).text(), /Funia: Jak brzmią te kroki/);
  await page.reload();
  await panel.getByText("Release downloads", { exact: true }).waitFor();
}

async function verifyMissingMediaAndConflict(page, project) {
  const asset = join(project, "media", "footsteps.wav");
  const source = await readFile(asset);
  const script = join(project, "production.yaml");
  await page.getByRole("link", { name: "Release demo" }).click();
  await page.getByRole("link", { name: "Edit script for Próba montażu" }).click();
  const panel = buildPanel(page);
  await panel.getByRole("status").getByText("Mix approved", { exact: true }).waitFor();
  await rm(asset);
  try {
    await panel.getByRole("button", { name: "Build release candidate" }).click();
    await panel.getByRole("status").getByText("Failed", { exact: true }).waitFor();
    const missing = panel.getByRole("list", { name: "Cue issues" });
    await missing.getByText("media file is missing", { exact: false }).waitFor();
    await missing.getByRole("link", { name: "FX01" }).click();
    assert.equal(await page.locator("#cue-FX01").evaluate(el => el === document.activeElement), true);
    assert.equal(await panel.getByRole("button", { name: "Approve mix" }).count(), 0);
    assert.equal(await panel.getByRole("button", { name: "Export release" }).count(), 0);
  } finally {
    await writeFile(asset, source);
  }

  await page.getByLabel("Pause (ms)", { exact: true }).fill("2750");
  const outside = (await readFile(script, "utf8")).replace("duration_ms: 2250", "duration_ms: 2500");
  assert.match(outside, /duration_ms: 2500/);
  await writeFile(script, outside);
  await page.getByRole("button", { name: "Save script" }).click();
  const conflict = page.getByRole("region", { name: "Script changed on disk" });
  await conflict.getByText(/duration_ms: 2500/).waitFor();
  assert.equal(await page.getByLabel("Pause (ms)", { exact: true }).inputValue(), "2750");
  assert.equal(await readFile(script, "utf8"), outside);
}

let browser;
try {
  await mkdir(workspace);
  await writeFile(join(scratch, "sitecustomize.py"), [
    "import ipaddress, sys",
    "def loopback_only(event, args):",
    "    if event == 'socket.connect' and isinstance(args[1], tuple):",
    "        if not ipaddress.ip_address(args[1][0]).is_loopback:",
    "            raise RuntimeError('Non-loopback Studio connection')",
    "    if event == 'socket.getaddrinfo' and args[0] not in ('127.0.0.1', '::1', 'localhost', None):",
    "        raise RuntimeError('Non-loopback Studio lookup')",
    "sys.addaudithook(loopback_only)",
  ].join("\n"));
  await writeFile(launcherBrowser, '#!/bin/sh\nprintf "%s\\n" "$1" > "$STUDIO_SMOKE_URL_LOG"\n');
  await chmod(launcherBrowser, 0o700);
  browser = await chromium.launch({
    executablePath: devBrowser || undefined,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
  });

  await runLauncher(browser, "audiobook", ["studio", "--no-browser"], async page => {
    await page.getByText("No projects in this workspace.").waitFor();
    await page.getByRole("main").getByRole("link", { name: "New project" }).click();
    assert.equal(await page.getByLabel("Production mode").inputValue(), "manual");
    await page.getByLabel("Project title").fill("The Orchard Recordings");
    await page.getByRole("button", { name: "Create project" }).click();
    await page.getByRole("heading", { name: "The Orchard Recordings" }).waitFor();
    assert.equal(await page.getByLabel("Production mode").inputValue(), "manual");

    await addEpisode(page, "CHAPTER01", "The first chapter");
    await addEpisode(page, "PROLOGUE", "Before sunrise");
    await page.getByRole("button", { name: "Move Before sunrise up" }).click();
    await page.getByText("Episode order saved.").waitFor();
    await page.getByRole("button", { name: "Rename Before sunrise" }).click();
    await page.getByLabel("Episode title", { exact: true }).fill("At sunrise");
    await page.getByRole("button", { name: "Save episode title" }).click();
    await page.getByText("At sunrise", { exact: true }).waitFor();

    await addCharacter(page, "narrator", "Narrator");
    await addCharacter(page, "guide", "Guide");
    await page.getByRole("button", { name: "Edit Narrator" }).click();
    await page.getByLabel("Character name").fill("Alicja Nowak");
    await page.getByLabel("Voice ID").fill("voice-example");
    await page.getByRole("button", { name: "Save character" }).click();
    await page.getByText("Alicja Nowak", { exact: true }).waitFor();

    await page.getByRole("button", { name: "Remove Guide" }).click();
    await page.getByRole("button", { name: "Remove character" }).click();
    await page.getByText("Character removed.").waitFor();
    await page.getByLabel("Project title").fill("Orchard at Dawn");
    await page.getByLabel("Production mode").selectOption("hybrid");
    await page.getByRole("button", { name: "Save settings" }).click();
    await page.getByRole("heading", { name: "Orchard at Dawn" }).waitFor();

    await page.reload();
    await page.getByRole("heading", { name: "Orchard at Dawn" }).waitFor();
    const episodeTitles = await page.getByRole("region", { name: "Episodes" }).locator("strong").allTextContents();
    assert.deepEqual(episodeTitles, ["At sunrise", "The first chapter"]);
    if (process.env.STUDIO_SCREENSHOT) await page.screenshot({ path: process.env.STUDIO_SCREENSHOT });
    await page.setViewportSize({ width: 390, height: 844 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  });

  await runLauncher(browser, "Audiobook Studio.command", [], async page => {
    await page.getByRole("link", { name: "Orchard at Dawn" }).click();
    await page.getByRole("heading", { name: "Orchard at Dawn" }).waitFor();
    assert.equal(await page.getByLabel("Production mode").inputValue(), "hybrid");
    await page.getByText("Alicja Nowak", { exact: true }).waitFor();

    const [directory] = (await readdir(workspace)).filter(name => name.startsWith("project-"));
    const manifest = join(workspace, directory, "project.yaml");
    const original = await readFile(manifest, "utf8");
    await page.getByLabel("Project title").fill("Unsaved Studio title");
    await writeFile(manifest, original.replace("title: Orchard at Dawn", "title: Edited outside Studio"));
    await page.getByRole("button", { name: "Save settings" }).click();
    await page.getByRole("heading", { name: "Project changed on disk" }).waitFor();
    await page.getByText("Edited outside Studio", { exact: false }).waitFor();
    assert.equal(await page.getByLabel("Project title").inputValue(), "Unsaved Studio title");
    await page.getByRole("button", { name: "Load disk version and discard draft" }).click();
    await page.getByRole("heading", { name: "Edited outside Studio" }).waitFor();
    assert.equal(await page.getByLabel("Project title").inputValue(), "Edited outside Studio");
    await page.getByLabel("Project title").fill("Offline project verified");
    await page.getByRole("button", { name: "Save settings" }).click();
    await page.getByRole("heading", { name: "Offline project verified" }).waitFor();
    assert.match(await readFile(manifest, "utf8"), /title: Offline project verified/);
    await verifyScriptEditor(page, manifest);
  });

  await runLauncher(browser, "audiobook", ["studio", "--no-browser"], page => verifyBlankBuild(page, demo));

  const releaseProject = join(workspace, "Release demo");
  await mkdir(releaseProject);
  for (const file of ["project.yaml", "production.yaml", "source.md", "media", "overrides"]) {
    await cp(join(demo, file), join(releaseProject, file), { recursive: true });
  }
  const provenance = ["release:", "  media:"];
  for (const file of ["media/biuro_intro.wav", "media/footsteps.wav", "overrides/F001.wav", "overrides/L001.wav"]) {
    const digest = createHash("sha256").update(await readFile(join(releaseProject, file))).digest("hex");
    provenance.push(`    ${digest}: {source: Isolated browser test fixture, rights: Test use only}`);
  }
  const releaseManifest = join(releaseProject, "project.yaml");
  await writeFile(releaseManifest, (await readFile(releaseManifest, "utf8")).replace(
    "release: {synthetic: true}", provenance.join("\n"),
  ));
  const gate = join(scratch, "allow-release-build");
  const builds = join(scratch, "release-build-count");
  await writeFile(gate, "");
  await writeFile(builds, "");
  const gatedLauncher = [
    "import os, sys, time",
    "from pathlib import Path",
    "from audiobook_engine.studio import rendering",
    "from audiobook_engine.studio.server import run_studio",
    "stage = rendering.stage_release_candidate",
    "def wait_to_render(*args, **kwargs):",
    "    with Path(sys.argv[2]).open('a') as log:",
    "        log.write('1')",
    "    for _ in range(300):",
    "        if Path(sys.argv[1]).exists():",
    "            return stage(*args, **kwargs)",
    "        time.sleep(0.1)",
    "    raise RuntimeError('The browser did not release its test gate')",
    "rendering.stage_release_candidate = wait_to_render",
    "run_studio(Path(os.environ['AUDIOBOOK_WORKSPACE']), port=0, ui_dir=None, open_browser=False)",
  ].join("\n");
  await runLauncher(browser, ".venv/bin/python", ["-c", gatedLauncher, gate, builds],
    page => verifyReleaseWorkflow(page, releaseProject, demo, gate, builds));
  await runLauncher(browser, "audiobook", ["studio", "--no-browser"], page => verifyMissingMediaAndConflict(page, releaseProject));

  const audioProject = join(workspace, "Audio demo");
  await mkdir(audioProject);
  for (const file of ["project.yaml", "production.yaml", "source.md"]) {
    await copyFile(join(demo, file), join(audioProject, file));
  }
  await runLauncher(browser, "audiobook", ["studio", "--no-browser"], page => verifyAudioEditor(page, audioProject, demo));

  const paidManifest = join(audioProject, "project.yaml");
  const paidSettings = [
    "mode: automatic", "synthesis:", "  provider: elevenlabs", "  model: eleven_flash_v2_5",
    "  request_format: wav_24000", "  rates:", "    eleven_flash_v2_5:",
    "      as_of: '2026-12-01'", "      credits_per_character: '0.5'",
    "sound_effect_rates:", "  eleven_text_to_sound_v2: {as_of: '2026-12-01', credits_per_second: '2'}",
    "budget:", "  episode_max_credits: {DEMO: 25}", "  max_variants_per_line: 3", "",
  ].join("\n");
  await writeFile(paidManifest, (await readFile(paidManifest, "utf8"))
    .replace("name: Funia\n", "name: Funia\n    voice: voice_funia\n")
    .replace("assets:\n", "assets:\n  waiting-effect:\n    sound_effect: {text: Birds in a courtyard, duration_ms: 1500}\n")
    + paidSettings);
  const calls = join(scratch, "fake-provider-requests");
  await writeFile(calls, "");
  // Only this test process installs the recording HTTP double. The production bundle uses the same API.
  const fakeLauncher = [
    "import os, sys, time",
    "from io import BytesIO",
    "from pathlib import Path",
    "import soundfile as sf",
    "sys.path.insert(0, sys.argv[1])",
    "from paid_support import FakeService, KEY",
    "from audiobook_engine import elevenlabs",
    "from audiobook_engine.studio.server import run_studio",
    "os.environ['ELEVENLABS_API_KEY'] = KEY",
    "wav = Path(sys.argv[2]).read_bytes()",
    "samples, sample_rate = sf.read(BytesIO(wav))",
    "mp3 = BytesIO()",
    "sf.write(mp3, samples, sample_rate, format='MP3')",
    "service = FakeService(wav)",
    "def record_request():",
    "    service.reported = '3' if Path(sys.argv[3]).stat().st_size else '13'",
    "    path, _ = service.requests[-1]",
    "    service.audio = mp3.getvalue() if path.startswith('/v1/sound-generation') else wav",
    "    with Path(sys.argv[3]).open('a') as log:",
    "        log.write('1')",
    "    time.sleep(1)",
    "service.on_request = record_request",
    "elevenlabs.http.client.HTTPSConnection = service.connection",
    "run_studio(Path(os.environ['AUDIOBOOK_WORKSPACE']), port=0, ui_dir=None, open_browser=False)",
  ].join("\n");
  await runLauncher(browser, ".venv/bin/python", [
    "-c", fakeLauncher, join(root, "tests"), join(demo, "overrides", "F001.wav"), calls,
  ], async page => {
    await verifySynthesis(page, calls);
    await verifyEffectGeneration(page, calls);
  });
} finally {
  await browser?.close();
  await rm(scratch, { recursive: true, force: true });
}
