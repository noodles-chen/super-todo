import { expect, test } from "@playwright/test";

test("collect, inspect full details, accept and reopen a local task", async ({
  page,
  request,
}) => {
  const title = `E2E 收集任务 ${Date.now()}`;
  let taskId: number | undefined;
  try {
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: "收集中", exact: true }),
    ).toBeVisible();
    await page.getByRole("button", { name: "添加收集任务" }).click();
    await page
      .getByRole("textbox", { name: "任务标题", exact: true })
      .fill(title);
    await page
      .getByRole("textbox", { name: "任务说明", exact: true })
      .fill("任务正文应默认完整展示。");
    await expect(page.getByRole("checkbox")).not.toBeChecked();
    await page.getByRole("button", { name: "收集任务", exact: true }).click();
    await expect(
      page.getByRole("heading", { name: title, exact: true }),
    ).toBeVisible();
    taskId = Number(page.url().split("/").at(-1));
    await expect(
      page.getByRole("group").getByText("任务正文应默认完整展示。", { exact: true }),
    ).toBeVisible();
    await page
      .getByRole("textbox", { name: "和 Codex 沟通" })
      .fill("保留未发送草稿");
    await page.reload();
    await expect(
      page.getByRole("textbox", { name: "和 Codex 沟通" }),
    ).toHaveValue("保留未发送草稿");
    await page.getByRole("button", { name: "标记完成", exact: true }).click();
    await expect(page.getByRole("button", { name: "重新打开" })).toBeVisible();
    await page.getByRole("button", { name: "重新打开" }).click();
    await expect(page.getByRole("button", { name: "开始执行" })).toBeVisible();
    await page.getByRole("button", { name: "返回看板" }).click();
    await page.getByRole("textbox", { name: "搜索任务" }).fill(title);
    await expect(
      page.getByRole("heading", { name: title, exact: true }),
    ).toBeVisible();
  } finally {
    if (taskId) await request.delete(`/api/v1/agent/tasks/${taskId}`);
  }
});
