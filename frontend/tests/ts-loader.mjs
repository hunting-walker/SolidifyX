/**
 * Node 原生 TypeScript 测试加载钩子。
 *
 * 为 `node --test` 解析相对无扩展名 `.ts` / `.tsx` / `/index.ts` 模块导入，
 * 避免修改前端 `src/` 内既有的 Vite/bundler 导入风格。
 */
import fs from "node:fs";
import { registerHooks } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

registerHooks({
  resolve(specifier, ctx, nextResolve) {
    if (
      (specifier.startsWith("./") || specifier.startsWith("../")) &&
      ctx.parentURL &&
      !/\.[a-z0-9]+$/i.test(specifier)
    ) {
      const base = path.resolve(path.dirname(fileURLToPath(ctx.parentURL)), specifier);
      for (const ext of [".ts", ".tsx", "/index.ts"]) {
        if (fs.existsSync(base + ext)) {
          return nextResolve(pathToFileURL(base + ext).href, ctx);
        }
      }
    }
    return nextResolve(specifier, ctx);
  },
});
