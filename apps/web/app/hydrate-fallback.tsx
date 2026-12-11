/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 */

import { useSyncExternalStore } from "react";
import { LogoSpinner } from "@/components/common/logo-spinner";

// 快照只取决于 React 是否正在接管静态 HTML，无需监听外部事件。
const subscribe = () => () => {};
const getClientSnapshot = () => true;
const getServerSnapshot = () => false;

export function HydrateFallback() {
  // 预渲染和接管时共用空占位，普通客户端渲染直接显示主题动画。
  const hydrated = useSyncExternalStore(subscribe, getClientSnapshot, getServerSnapshot);
  if (!hydrated) return <div />;

  return (
    <div className="relative flex h-screen w-full items-center justify-center bg-canvas">
      <LogoSpinner />
    </div>
  );
}
