import { appendFileSync, existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = process.cwd();
const build = JSON.parse(readFileSync(join(root, "kiospanel", "build.json"), "utf8"));
const folder = join(root, process.env.APP_DIR);
const read = (name) => (existsSync(join(folder, name)) ? readFileSync(join(folder, name), "utf8") : "");

function stop(message) {
  console.error(`KIOSPANEL_ERROR: ${message}`);
  process.exit(1);
}

function json(name) {
  try {
    return JSON.parse(read(name) || "{}");
  } catch (error) {
    return stop(`${name} tidak valid: ${error.message}`);
  }
}

if (!existsSync(folder)) {
  stop("Folder aplikasi tidak ada di GitHub. Backup panel dulu, lalu build lagi.");
}

const libraries = json("package.json").dependencies || {};
const nativeFolder = join(folder, build.platform === "iphone" ? "ios" : "android");
let kind = build.kind;
if (kind === "expo" && existsSync(nativeFolder)) {
  kind = "react_native";
}

if (kind === "expo" && existsSync(join(folder, "app.json"))) {
  const data = json("app.json");
  const expo = data.expo || {};
  expo.name = expo.name || build.name;
  expo.slug = expo.slug || build.slug;
  expo.android = expo.android || {};
  expo.android.package = expo.android.package || build.package;
  expo.android.versionCode = expo.android.versionCode || build.versionCode;
  expo.ios = expo.ios || {};
  expo.ios.bundleIdentifier = expo.ios.bundleIdentifier || build.bundle;
  expo.ios.buildNumber = expo.ios.buildNumber || String(build.versionCode);
  expo.ios.infoPlist = expo.ios.infoPlist || {};
  if (expo.ios.infoPlist.ITSAppUsesNonExemptEncryption === undefined) {
    expo.ios.infoPlist.ITSAppUsesNonExemptEncryption = false;
  }
  data.expo = expo;
  writeFileSync(join(folder, "app.json"), JSON.stringify(data, null, 2));
}

const capacitor = parseInt(String(libraries["@capacitor/core"] || "").replace(/^[^0-9]+/, ""), 10) || 0;
const java = parseInt(read(".java-version").trim(), 10) || (capacitor >= 7 ? 21 : 17);
const javaHome = process.env[`JAVA_HOME_${java}_X64`];
const lines = [`APP_KIND=${kind}`];
if (build.platform === "android") {
  if (!javaHome) {
    stop(`Java ${java} tidak ada di komputer GitHub. Pakai 11, 17, 21, atau 25 di file .java-version.`);
  }
  lines.push(`JAVA_HOME=${javaHome}`);
  appendFileSync(process.env.GITHUB_PATH, `${join(javaHome, "bin")}\n`);
}
appendFileSync(process.env.GITHUB_ENV, `${lines.join("\n")}\n`);
console.log(`Project ${kind} siap di-build untuk ${build.platform}.`);
