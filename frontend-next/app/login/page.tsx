"use client";

import { Suspense, useEffect, useMemo, useState, type FormEvent } from "react";
import { useSearchParams } from "next/navigation";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { fetchTradingRuntimeStatus } from "@/features/trading/api";
import { ApiClientError } from "@/lib/api/client";
import { loginApp } from "@/lib/app-auth";

function sanitizeNextHref(value: string | null) {
  if (!value || !/^\/(?![/\\])/.test(value)) {
    return "/dashboard";
  }
  return value;
}

function hardNavigate(nextHref: string) {
  if (typeof window === "undefined") {
    return;
  }
  window.location.assign(nextHref);
}

export default function LoginPage() {
  return (
    <Suspense fallback={null}>
      <LoginPageContent />
    </Suspense>
  );
}

function LoginPageContent() {
  const searchParams = useSearchParams();
  const nextHref = useMemo(() => sanitizeNextHref(searchParams.get("next")), [searchParams]);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  // Someone who is already logged in goes straight to the page they asked for.
  useEffect(() => {
    let disposed = false;
    fetchTradingRuntimeStatus()
      .then((status) => {
        if (!disposed && status.appAuthenticated) hardNavigate(nextHref);
      })
      .catch(() => undefined);
    return () => {
      disposed = true;
    };
  }, [nextHref]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const formData = new FormData(event.currentTarget);
    const username = String(formData.get("username") ?? "").trim();
    const password = String(formData.get("password") ?? "");
    if (!username || !password) {
      setProblem("Enter your username and password.");
      return;
    }
    setPending(true);
    setProblem(null);
    try {
      await loginApp({ username, password });
      hardNavigate(nextHref);
    } catch (error) {
      setPending(false);
      setProblem(
        error instanceof ApiClientError && (error.status === 401 || error.status === 403)
          ? "That username or password is not right."
          : "Could not log in. The app may be restarting; try again in a minute.",
      );
    }
  }

  return (
    <main className="flex min-h-dvh items-center justify-center px-4 py-10">
      <div className="w-full max-w-sm">
        <h1 className="text-2xl font-semibold tracking-tight">Kite Algo</h1>
        <p className="mt-1 text-muted-foreground">Strategies keep running whether or not you are logged in.</p>
        <form className="mt-6 grid gap-4" onSubmit={handleSubmit}>
          <div className="grid gap-1.5">
            <Label htmlFor="username">Username</Label>
            <Input id="username" name="username" autoComplete="username" autoCapitalize="none" className="h-11" />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="password">Password</Label>
            <Input id="password" type="password" name="password" autoComplete="current-password" className="h-11" />
          </div>
          {problem ? (
            <p role="alert" className="text-loss">
              {problem}
            </p>
          ) : null}
          <Button type="submit" disabled={pending} className="h-11">
            {pending ? "Logging in" : "Log in"}
          </Button>
        </form>
      </div>
    </main>
  );
}
