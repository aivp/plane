/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 */

import { createElement } from "react";
import { renderToString } from "react-dom/server";
import { afterEach, expect, test, vi } from "vitest";
import { HydrateFallback } from "../app/hydrate-fallback";

// 只有浏览器能读到偏好；用简单的图片节点表示主题加载动画。
vi.mock("next-themes", () => ({
  useTheme: () => ({ resolvedTheme: typeof window === "undefined" ? undefined : "dark" }),
}));
vi.mock("@/components/common/logo-spinner", () => ({ LogoSpinner: () => createElement("img") }));

afterEach(() => vi.unstubAllGlobals());

test("已有深色主题时，浏览器首帧仍与构建出的占位内容一致", () => {
  const html = renderToString(createElement(HydrateFallback));
  vi.stubGlobal("window", {});
  expect(renderToString(createElement(HydrateFallback))).toBe(html);
});
