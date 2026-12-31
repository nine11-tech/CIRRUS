import { describe, expect, it } from "vitest";
import { restConfig, sameOriginBase } from "../src/api/rest-config.js";

const page = "https://cirrus.test/teacher/index.html?view=1";

describe("REST bases stay on the page's origin", () => {
  it.each([
    ["/api/v1", "https://cirrus.test/api/v1"],
    ["/api/v1/", "https://cirrus.test/api/v1"],
    ["api/v1", "https://cirrus.test/teacher/api/v1"],
    ["../api/v1", "https://cirrus.test/api/v1"],
    ["https://cirrus.test/api/v1", "https://cirrus.test/api/v1"],
    ["https://CIRRUS.test:443/api/v1", "https://cirrus.test/api/v1"],
    ["//cirrus.test/api/v1", "https://cirrus.test/api/v1"],
  ])("accepts %s", (base, resolved) => {
    expect(sameOriginBase(base, page)).toBe(resolved);
  });

  it.each([
    "//host", "//host/api/v1", "/\\host", "/\\host/api/v1", "\\\\host/api/v1", "/\t/host/api/v1", " //host/api/v1",
    "https://other.test/api/v1", "https://cirrus.test.other.test/api/v1", "https://cirrus.test:8443/api/v1",
    "http://cirrus.test/api/v1", "https://cirrus.test@other.test/api/v1",
    "javascript:alert(1)", "data:text/plain,x", "blob:https://cirrus.test/id", "https://",
  ])("refuses %j", (base) => {
    expect(() => sameOriginBase(base, page)).toThrow(/API bases must/);
  });

  it.each(["/api/v1?x=1", "/api/v1#x", "/api/v1?", "https://synthetic@cirrus.test/api/v1"])("refuses %s, which cannot be a prefix", (base) => {
    expect(() => sameOriginBase(base, page)).toThrow(/credentials, a query or a fragment/);
  });

  it("returns an absolute URL, so a path starting with // cannot change host when it is used", () => {
    const resolved = sameOriginBase("/.//host/api", page);
    expect(new URL(`${resolved}/auth/me`, page).origin).toBe("https://cirrus.test");
  });

  it("checks both bases and keeps the defaults", () => {
    expect(restConfig({}, page)).toEqual({
      apiBase: "https://cirrus.test/api/v1", keystoneBase: "https://cirrus.test/identity/v3", userDomain: "Default",
    });
    for (const name of ["VITE_API_BASE", "VITE_KEYSTONE_BASE"] as const) {
      expect(() => restConfig({ [name]: "//host" }, page)).toThrow("API bases must stay on the page's origin.");
    }
  });
});
