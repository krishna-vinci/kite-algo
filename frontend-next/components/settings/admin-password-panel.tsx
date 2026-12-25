"use client";

import { useState, type FormEvent } from "react";
import { toast } from "sonner";

import { Section } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { authErrorMessage, changeAdminPassword, MIN_PASSWORD_LENGTH } from "@/lib/app-auth";

const FIELDS = [
  { name: "current-password", label: "Current password", autoComplete: "current-password" },
  { name: "new-password", label: `New password (${MIN_PASSWORD_LENGTH} characters or more)`, autoComplete: "new-password" },
  { name: "confirm-password", label: "Repeat new password", autoComplete: "new-password" },
];

/** Changes the password for this app. It has nothing to do with the Kite login. */
export function AdminPasswordPanel() {
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const current = String(data.get("current-password") ?? "");
    const next = String(data.get("new-password") ?? "");
    if (!current) {
      setProblem("Enter your current password.");
      return;
    }
    if (next.length < MIN_PASSWORD_LENGTH) {
      setProblem(`Use at least ${MIN_PASSWORD_LENGTH} characters.`);
      return;
    }
    if (next !== data.get("confirm-password")) {
      setProblem("The two new passwords do not match.");
      return;
    }
    setPending(true);
    setProblem(null);
    try {
      await changeAdminPassword({ current_password: current, new_password: next });
      form.reset();
      toast.success("Password changed. Other devices have been logged out.");
    } catch (error) {
      setProblem(authErrorMessage(error, "Could not change the password. Try again in a minute."));
    } finally {
      setPending(false);
    }
  }

  return (
    <Section title="App password">
      <form className="grid w-full max-w-sm gap-4" onSubmit={handleSubmit}>
        {FIELDS.map((field) => (
          <div key={field.name} className="grid gap-1.5">
            <Label htmlFor={field.name}>{field.label}</Label>
            <Input id={field.name} name={field.name} type="password" autoComplete={field.autoComplete} className="h-11" />
          </div>
        ))}
        {problem ? (
          <p role="alert" className="text-loss">
            {problem}
          </p>
        ) : null}
        <Button type="submit" disabled={pending} className="h-11">
          {pending ? "Changing" : "Change password"}
        </Button>
      </form>
      <p className="mt-2 text-muted-foreground">
        Changing it logs out your other devices. Strategies keep running, and your Kite login is not affected.
      </p>
    </Section>
  );
}
