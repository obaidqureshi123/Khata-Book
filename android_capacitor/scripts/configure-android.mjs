import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const capRoot = path.resolve(__dirname, "..");
const repoRoot = path.resolve(capRoot, "..");

// 1. Optionally update server.url from KHATA_SERVER_URL env var (never stores secrets)
const configPath = path.join(capRoot, "capacitor.config.json");
const config = JSON.parse(fs.readFileSync(configPath, "utf8"));
if (process.env.KHATA_SERVER_URL && process.env.KHATA_SERVER_URL.trim()) {
  const cleanUrl = process.env.KHATA_SERVER_URL.trim().replace(/\/+$/, "");
  config.server = config.server || {};
  config.server.url = cleanUrl;
  config.server.cleartext = cleanUrl.startsWith("http://");
  fs.writeFileSync(configPath, JSON.stringify(config, null, 2) + "\n", "utf8");
  console.log("Updated capacitor.config.json server.url ->", cleanUrl);
}

// 2. Copy Khata Book icons into Android mipmap & splash folders
const icon192 = path.join(repoRoot, "khata_app", "static", "icons", "icon-192.png");
const icon512 = path.join(repoRoot, "khata_app", "static", "icons", "icon-512.png");
const resRoot = path.join(capRoot, "android", "app", "src", "main", "res");

if (fs.existsSync(icon192) && fs.existsSync(icon512)) {
  const mipmapDirs = ["mipmap-mdpi", "mipmap-hdpi", "mipmap-xhdpi", "mipmap-xxhdpi", "mipmap-xxxhdpi"];
  for (const dir of mipmapDirs) {
    const targetDir = path.join(resRoot, dir);
    if (!fs.existsSync(targetDir)) continue;
    const src = dir === "mipmap-mdpi" || dir === "mipmap-hdpi" ? icon192 : icon512;
    fs.copyFileSync(src, path.join(targetDir, "ic_launcher.png"));
    fs.copyFileSync(src, path.join(targetDir, "ic_launcher_round.png"));
    fs.copyFileSync(src, path.join(targetDir, "ic_launcher_foreground.png"));
  }

  const splashDirs = [
    "drawable",
    "drawable-port-mdpi", "drawable-port-hdpi", "drawable-port-xhdpi", "drawable-port-xxhdpi", "drawable-port-xxxhdpi",
    "drawable-land-mdpi", "drawable-land-hdpi", "drawable-land-xhdpi", "drawable-land-xxhdpi", "drawable-land-xxxhdpi"
  ];
  for (const dir of splashDirs) {
    const targetDir = path.join(resRoot, dir);
    if (!fs.existsSync(targetDir)) continue;
    fs.copyFileSync(icon512, path.join(targetDir, "splash.png"));
  }
  console.log("Synced Khata Book launcher icons and splash screens.");
}
