import { defineConfig } from "astro/config";
import tailwindcss from "@tailwindcss/vite";

const env = globalThis.process?.env ?? {};
const base = env.ASTRO_BASE || "/";

export default defineConfig({
  site: "https://hexflow-bandung.wiliamjeremy8912.workers.dev",
  base,
  output: "static",
  vite: {
    plugins: [tailwindcss()],
  },
});
