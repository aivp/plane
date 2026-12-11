/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 */

import { useEffect, useState } from "react";
import { LogoSpinner } from "@/components/common/logo-spinner";

export function HydrateFallback() {
  const [mounted, setMounted] = useState(false);

  // 预渲染和浏览器首帧共用空占位，挂载后再显示当前主题的动画。
  useEffect(() => setMounted(true), []);
  if (!mounted) return <div />;

  return (
    <div className="relative flex h-screen w-full items-center justify-center bg-canvas">
      <LogoSpinner />
    </div>
  );
}
