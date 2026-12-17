import { defineConfig } from "astro/config";
import tailwindcss from "@tailwindcss/vite";

const env = globalThis.process?.env ?? {};
const base = env.ASTRO_BASE || (env.GITHUB_ACTIONS === "true" ? "/HexFlow" : "/");

export default defineConfig({
  site: "https://poquyu.github.io",
  base,
  output: "static",
  vite: {
    plugins: [tailwindcss()],
  },
});
