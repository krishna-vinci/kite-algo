"use client";

import { useParams } from "next/navigation";

import { IdeaPage } from "@/features/ideas/components/idea-page";

export default function IdeaRoute() {
  const params = useParams<{ ideaId: string }>();
  return <IdeaPage ideaId={params.ideaId} />;
}
