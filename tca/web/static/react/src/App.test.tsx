import { render, screen } from "@testing-library/react";
import { beforeEach, test, expect, vi } from "vitest";
import ReactStreamApp from "./ReactStreamApp";

beforeEach(() => {
  // make a fake EventSource class
  (globalThis as any).EventSource = class {
    onopen: any = null;
    onerror: any = null;
    addEventListener() {}
    close() {}
  };

  // make a fake IntersectionObserver class
  (globalThis as any).IntersectionObserver = class {
    observe() {}
    disconnect() {}
  };

  // replace fetch with a mock that returns test data
  global.fetch = vi.fn(() =>
    Promise.resolve({
      json: () =>
        Promise.resolve({
          rows: [
            {
              id: "1",
              folder: "Test",
              date_utc: "2026-01-01T00:00:00",
              chat_title: "Hello World",
              text_original: "This is a test row",
              link: null,
            },
          ],
        }),
    } as any)
  ) as any;
});

test("renders rows received from API", async () => {
  render(<ReactStreamApp />);
  const el = await screen.findByText("Hello World");
  expect(el).not.toBeNull();
});