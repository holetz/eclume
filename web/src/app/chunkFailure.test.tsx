// A chunk that fails to load (old tab after a deploy, network drop) must not take the page, the queued files or the text
// typed in a form with it. The app's own handler (`watchChunkReload`, as in `main.tsx`) is the real one here, and the
// failing chunk does what Vite does: it fires `vite:preloadError`, then the `import()` rejects.
import { QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useState } from "react";
import { createMemoryRouter } from "react-router";
import { RouterProvider } from "react-router/dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppShell } from "./AppShell";
import { askBeforeLeavingWhileTyped, watchChunkReload } from "./chunkReload";
import { createQueryClient } from "./queryClient";
import { RootError } from "./RouteError";
import { useImportContext } from "../features/import/importContext";
import {
  checkEnvironment,
  convertAudio,
  probeMedia,
  readRecordedAt,
} from "../lib/media-convert";

const STAMP = "eclume-recarga-chunk";
const CHUNK_ERROR =
  "Failed to fetch dynamically imported module: /assets/old-1a2b3c.js";

const chunks = vi.hoisted(() => ({
  failing: false,
  events: [] as Event[],
  sending: false,
}));

/** A chunk that does not load: Vite fires the event, then the `import()` rejects. */
function missingChunk(): never {
  const event = new Event("vite:preloadError", { cancelable: true });
  chunks.events.push(event);
  window.dispatchEvent(event);
  throw new Error(CHUNK_ERROR);
}

// The event fires in the factory, as in Vite's preload helper; Vitest wraps what the factory throws, so the rejection
// reaching React is the wrapper (with the chunk error as its cause), not Vite's own message.
vi.mock("../features/help/HelpDrawerBody", () => {
  if (chunks.failing) missingChunk();
  return { default: () => <p>Help body</p> };
});
vi.mock("./ConfirmDialog", () => {
  if (chunks.failing) missingChunk();
  return { ConfirmDialog: () => <p>Real confirm dialog</p> };
});
vi.mock("../lib/media-convert", async (original) => ({
  ...(await original<typeof import("../lib/media-convert")>()),
  checkEnvironment: vi.fn(),
  convertAudio: vi.fn(),
  probeMedia: vi.fn(),
  readRecordedAt: vi.fn(),
}));
// The real queue, with "sending" controlled by the test.
vi.mock("../features/import/useImportQueue", async (original) => {
  const actual =
    await original<typeof import("../features/import/useImportQueue")>();
  return {
    ...actual,
    useImportQueue: () => ({
      ...actual.useImportQueue(),
      sending: chunks.sending,
    }),
  };
});

let stopWatching = () => {};

beforeEach(() => {
  chunks.failing = false;
  chunks.events = [];
  chunks.sending = false;
  window.sessionStorage.clear();
  vi.resetModules();
  stopWatching = watchChunkReload();
  vi.mocked(checkEnvironment).mockReturnValue({
    secureContext: true,
    webCodecs: true,
    subtleCrypto: true,
  });
  vi.mocked(probeMedia).mockResolvedValue({
    durationSec: 60,
    hasAudio: true,
    estimatedBytes: 1,
    engine: "webcodecs",
  });
  vi.mocked(readRecordedAt).mockResolvedValue({
    at: new Date("2026-09-19T14:02:00Z"),
    source: "metadata",
    precision: "minute",
    detail: "mvhd",
  });
  vi.mocked(convertAudio).mockResolvedValue({
    blob: new Blob(["x"]),
    sha256: "abc",
    durationSec: 60,
    engine: "webcodecs",
  });
});

afterEach(() => {
  stopWatching();
  window.sessionStorage.clear();
  vi.clearAllMocks();
});

/** The page under the shell: it queues one file and lists the queue. */
function QueuePage() {
  const queue = useImportContext();
  const { add } = queue;
  useEffect(
    () =>
      add([
        new File(["a"], "kickoff.m4a", { lastModified: 1_790_000_000_000 }),
      ]),
    [add],
  );
  return (
    <section>
      <h1>Pagina</h1>
      <ul aria-label="queue">
        {queue.items.map((item) => (
          <li key={item.id}>
            {item.file.name} {item.state.kind}
          </li>
        ))}
      </ul>
    </section>
  );
}

function renderShell(onLogout = vi.fn()) {
  const router = createMemoryRouter(
    [
      {
        errorElement: <RootError />,
        children: [
          {
            element: (
              <AppShell
                user={{ name: "Mariana", email: "m@e.org" }}
                onLogout={onLogout}
              />
            ),
            children: [{ path: "/", element: <QueuePage /> }],
          },
        ],
      },
    ],
    { initialEntries: ["/"] },
  );
  render(
    <QueryClientProvider client={createQueryClient({ retry: false })}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return onLogout;
}

/** The page was reloaded for a failed chunk: the listener took the event and stamped the window. */
const reloaded = () =>
  chunks.events.length > 0 &&
  chunks.events.every((e) => e.defaultPrevented) &&
  window.sessionStorage.getItem(STAMP) !== null;
function notReloaded() {
  expect(chunks.events.length).toBeGreaterThan(0);
  expect(chunks.events.every((e) => !e.defaultPrevented)).toBe(true);
  expect(window.sessionStorage.getItem(STAMP)).toBeNull();
}

describe("a shell chunk fails while files are queued", () => {
  it("the help drawer failing keeps the page and the queue, and says what happened", async () => {
    renderShell();
    await screen.findByText("kickoff.m4a ready");
    chunks.failing = true;
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Ajuda" }));
    await user.click(
      within(screen.getByRole("menu", { name: "Ajuda" })).getByRole(
        "menuitem",
        { name: /Ajuda desta página/ },
      ),
    );

    await waitFor(() => expect(chunks.events.length).toBeGreaterThan(0));
    notReloaded();
    // The drawer says so and offers the reload, the person's choice. Not the full-page error: the shell, the page and
    // the queue are all still there.
    const drawer = await screen.findByRole("dialog", { name: "Ajuda" });
    expect(
      await within(drawer).findByRole("button", { name: "Recarregar" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("navigation", { name: "Principal" }),
    ).toBeInTheDocument();
    expect(screen.getByText("kickoff.m4a ready")).toBeInTheDocument();
  });

  it("the confirmation dialog failing still asks before logging out over an upload", async () => {
    chunks.sending = true;
    const onLogout = renderShell();
    await screen.findByText("kickoff.m4a ready");
    chunks.failing = true;
    const user = userEvent.setup();
    await user.click(
      within(screen.getByRole("banner")).getByRole("button", { name: "Sair" }),
    );

    await waitFor(() => expect(chunks.events.length).toBeGreaterThan(0));
    notReloaded();
    expect(onLogout).not.toHaveBeenCalled();
    expect(screen.getByText("kickoff.m4a ready")).toBeInTheDocument();
    const ask = await screen.findByRole("dialog", {
      name: "Sair durante o envio?",
    });
    expect(ask).toHaveTextContent("O envio em andamento será interrompido.");
    await user.click(within(ask).getByRole("button", { name: "Cancelar" }));
    expect(onLogout).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await user.click(
      within(screen.getByRole("banner")).getByRole("button", { name: "Sair" }),
    );
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Sair",
      }),
    );
    expect(onLogout).toHaveBeenCalledTimes(1);
  });
});

describe("text typed in any field", () => {
  function routeChunkFails() {
    try {
      missingChunk();
    } catch {
      // The rejection goes to the router's error element.
    }
  }

  function fields() {
    render(
      <form>
        <textarea aria-label="Composer" />
        <input aria-label="Name" defaultValue="Maria" />
        <input aria-label="Search" type="search" />
        <input aria-label="Agree" type="checkbox" />
      </form>,
    );
    return userEvent.setup();
  }

  it("is never reloaded over, in a field with no leave guard", async () => {
    const user = fields();
    await user.type(
      screen.getByRole("textbox", { name: "Composer" }),
      "a question not sent yet",
    );
    routeChunkFails();
    notReloaded();
  });

  it("holds the reload in any text field, whatever its type", async () => {
    const user = fields();
    await user.type(
      screen.getByRole("searchbox", { name: "Search" }),
      "kickoff",
    );
    routeChunkFails();
    notReloaded();
  });

  it("is not released by submitting, only by the form (or the field) leaving the page", async () => {
    const user = fields();
    const composer = screen.getByRole<HTMLTextAreaElement>("textbox", {
      name: "Composer",
    });
    await user.type(composer, "hello");
    // A submit whose save may fail: the text could still be there, so the protection stays.
    fireEvent.submit(composer.form!);
    routeChunkFails();
    notReloaded();

    cleanup();
    window.sessionStorage.clear();
    chunks.events = [];
    routeChunkFails();
    expect(reloaded()).toBe(true);
  });

  it("holds the reload for a form whose typed text became a chip and left the field empty", async () => {
    const { TagInput } = await import("../features/organize/TagInput");
    function Tags() {
      const [tags, setTags] = useState<string[]>([]);
      return (
        <form>
          <TagInput
            id="tags"
            value={tags}
            onChange={setTags}
            listLabel="Tags"
            itemLabel="tag"
          />
        </form>
      );
    }
    render(<Tags />);
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox"), "kickoff{Enter}");
    expect(screen.getByRole("textbox")).toHaveValue("");
    routeChunkFails();
    notReloaded();
  });

  it("holds the reload for a select or a checkbox changed in a form, never for a lone one", async () => {
    const user = fields();
    await user.click(screen.getByRole("checkbox", { name: "Agree" }));
    routeChunkFails();
    notReloaded();
    cleanup();
    window.sessionStorage.clear();
    chunks.events = [];
    render(<input aria-label="Alone" type="checkbox" />);
    await user.click(screen.getByRole("checkbox", { name: "Alone" }));
    routeChunkFails();
    expect(reloaded()).toBe(true);
  });

  it("an untouched form and a prefilled field do not hold the reload", () => {
    fields();
    routeChunkFails();
    expect(reloaded()).toBe(true);
  });

  it("holds no field once it leaves the page: not the reload, not the value", async () => {
    render(<input aria-label="Password" type="password" />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Password"), "secret");
    cleanup();
    routeChunkFails();
    expect(reloaded()).toBe(true);
  });
});

describe("the help drawer Reload button", () => {
  it("asks with the browser prompt only while its listener is on the page and text is typed", async () => {
    render(<textarea aria-label="Composer" />);
    const user = userEvent.setup();
    const leave = () => {
      const event = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    };
    // Registered when the error is shown, before any click.
    const stop = askBeforeLeavingWhileTyped();
    expect(leave()).toBe(false);

    await user.type(screen.getByRole("textbox"), "draft");
    expect(leave()).toBe(true);

    // Removed when the error leaves: closing the tab afterwards asks nothing new.
    stop();
    expect(leave()).toBe(false);
  });
});
