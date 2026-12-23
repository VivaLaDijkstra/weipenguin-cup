import { defineConfig } from "vite";

// 前端构建输出固定到 frontend/dist（FastAPI 本地静态托管与 vercel.json outputDirectory 均指向它）。
// 本地开发 `npm run dev` 时 /api/* 代理到本机 FastAPI（uvicorn 默认 8000 端口）。
export default defineConfig({
  base: "/",
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
      },
    },
  },
});
