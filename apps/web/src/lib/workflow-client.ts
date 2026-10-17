import "server-only";

import { z } from "zod";

import {
  sampleSchema,
  sampleListSchema,
  sampleClipListSchema,
  type SampleRequest,
  viewingAvailabilitySchema,
  analyticsSyncResponseSchema,
  artifactCleanupResponseSchema,
  healthSchema,
  processingConfigurationSchema,
  sourceListSchema,
  sourceSchema,
  sourceResetResponseSchema,
  sourceScanResponseSchema,
  workflowRunListSchema,
  workflowRunSchema,
  workflowControlSchema,
  youtubeConnectionSchema,
  youtubeOAuthStartSchema,
  type Health,
  type AnalyticsSyncResponse,
  type ArtifactCleanupResponse,
  type ProcessingConfiguration,
  type Source,
  type SourceResetResponse,
  type SourceScanResponse,
  type WorkflowAction,
  type WorkflowActionRequest,
  type WorkflowControl,
  type WorkflowRun,
  type YouTubeConnection,
} from "@greenlight/contracts";

import { environment } from "./env";

export class WorkflowServiceError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

export type CollectionPage<T> = {
  items: T[];
  total: number;
};

type PageOptions = {
  limit?: number;
  offset?: number;
};

type SourcePageOptions = PageOptions & {
  status?: Source["status"];
};

async function request(path: string, init?: RequestInit): Promise<unknown> {
  const headers = new Headers(init?.headers);
  headers.set("accept", "application/json");
  if (init?.body) {
    headers.set("content-type", "application/json");
  }
  if (environment.WORKFLOW_SERVICE_TOKEN) {
    headers.set("x-greenlight-token", environment.WORKFLOW_SERVICE_TOKEN);
  }

  const response = await fetch(
    new URL(path, environment.WORKFLOW_SERVICE_URL),
    {
      ...init,
      cache: "no-store",
      headers,
    },
  );
  const body = (await response.json().catch(() => null)) as {
    detail?: string;
  } | null;
  if (!response.ok) {
    throw new WorkflowServiceError(
      body?.detail ?? `Workflow service returned ${response.status}`,
      response.status,
    );
  }
  return body;
}

export async function getWorkflowHealth(): Promise<Health> {
  return healthSchema.parse(await request("/health/ready"));
}

export async function deleteSourceRuns(
  sourceId: string,
): Promise<SourceResetResponse> {
  return sourceResetResponseSchema.parse(
    await request(`/v1/sources/${sourceId}/runs`, { method: "DELETE" }),
  );
}

export async function getWorkflowControl(): Promise<WorkflowControl> {
  return workflowControlSchema.parse(await request("/v1/control"));
}

export async function setWorkflowPaused(
  processingPaused: boolean,
): Promise<WorkflowControl> {
  return workflowControlSchema.parse(
    await request("/v1/control", {
      method: "PUT",
      body: JSON.stringify({ processingPaused }),
    }),
  );
}

export async function getWorkflowConfigurationDefaults(): Promise<ProcessingConfiguration> {
  return processingConfigurationSchema.parse(
    await request("/v1/configuration/defaults"),
  );
}

export async function validateWorkflowConfiguration(
  configuration: ProcessingConfiguration,
): Promise<void> {
  processingConfigurationSchema.parse(
    await request("/v1/configuration/validate", {
      method: "POST",
      body: JSON.stringify(configuration),
    }),
  );
}

export async function listWorkflowRunPage({
  limit = 50,
  offset = 0,
}: PageOptions = {}): Promise<CollectionPage<WorkflowRun>> {
  return workflowRunListSchema.parse(
    await request(`/v1/workflows?limit=${limit}&offset=${offset}`),
  );
}

export async function listWorkflowRuns(): Promise<WorkflowRun[]> {
  return (await listWorkflowRunPage()).items;
}

export async function listOpenWorkflowRuns(): Promise<WorkflowRun[]> {
  return workflowRunListSchema.parse(await request("/v1/workflows/open")).items;
}

export async function listSourcePage({
  limit = 200,
  offset = 0,
  status,
}: SourcePageOptions = {}): Promise<CollectionPage<Source>> {
  const query = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
  });
  if (status) query.set("status", status);
  return sourceListSchema.parse(await request(`/v1/sources?${query}`));
}

export async function listSources(): Promise<Source[]> {
  return (await listSourcePage()).items;
}

export async function getSource(sourceId: string): Promise<Source> {
  return sourceSchema.parse(await request(`/v1/sources/${sourceId}`));
}

export async function listSourceWorkflowRuns(
  sourceId: string,
): Promise<WorkflowRun[]> {
  return workflowRunListSchema.parse(
    await request(`/v1/sources/${sourceId}/runs`),
  ).items;
}

export async function scanSources(): Promise<SourceScanResponse> {
  return sourceScanResponseSchema.parse(
    await request("/v1/sources/scan", {
      method: "POST",
      body: JSON.stringify({ ownershipAcknowledged: true }),
    }),
  );
}

export async function createWorkflowRun(
  sourceId: string,
  configRevision: number,
): Promise<WorkflowRun> {
  return workflowRunSchema.parse(
    await request(`/v1/sources/${sourceId}/runs`, {
      method: "POST",
      body: JSON.stringify({ configRevision }),
    }),
  );
}

export async function sendWorkflowAction(
  runId: string,
  action: WorkflowAction,
  options: Omit<WorkflowActionRequest, "action"> = {},
): Promise<WorkflowRun> {
  return workflowRunSchema.parse(
    await request(`/v1/workflows/${runId}/actions`, {
      method: "POST",
      body: JSON.stringify({ action, ...options }),
    }),
  );
}

export async function requestPublicationAction(
  uploadId: string,
  action: "skip" | "retry",
): Promise<WorkflowRun> {
  return workflowRunSchema.parse(
    await request(`/v1/publications/${uploadId}/actions`, {
      method: "POST",
      body: JSON.stringify({ action }),
    }),
  );
}

export async function getYouTubeConnection(): Promise<YouTubeConnection> {
  return youtubeConnectionSchema.parse(await request("/v1/youtube/connection"));
}

export async function syncYouTubeAnalytics(): Promise<AnalyticsSyncResponse> {
  return analyticsSyncResponseSchema.parse(
    await request("/v1/analytics/sync", {
      method: "POST",
      body: JSON.stringify({}),
    }),
  );
}

export async function cleanupArtifacts(
  confirmDeletion: boolean,
  previewToken: string | null = null,
): Promise<ArtifactCleanupResponse> {
  return artifactCleanupResponseSchema.parse(
    await request("/v1/maintenance/artifacts/cleanup", {
      method: "POST",
      body: JSON.stringify({ confirmDeletion, previewToken }),
    }),
  );
}

export async function startYouTubeOAuth(): Promise<string> {
  return youtubeOAuthStartSchema.parse(
    await request("/v1/youtube/oauth/start", { method: "POST" }),
  ).authorizationUrl;
}

export async function completeYouTubeOAuth(
  code: string,
  state: string,
): Promise<YouTubeConnection> {
  return youtubeConnectionSchema.parse(
    await request("/v1/youtube/oauth/callback", {
      method: "POST",
      body: JSON.stringify({ code, state }),
    }),
  );
}

export async function generateSceneMetadata(
  videoName: string,
  subtitles: string,
) {
  return z
    .object({
      title: z.string().trim().min(1).max(100),
      description: z.string().trim().min(1).max(5_000),
      tags: z.array(z.string().trim().min(1).max(100)).min(1).max(10),
    })
    .parse(
      await request("/v1/scene-metadata", {
        method: "POST",
        body: JSON.stringify({ videoName, subtitles }),
        signal: AbortSignal.timeout(150_000),
      }),
    );
}

export async function refreshPublicationAvailability(uploadId: string) {
  return viewingAvailabilitySchema.parse(
    await request(`/v1/publications/${uploadId}/availability/refresh`, {
      method: "POST",
    }),
  );
}

export async function listSamples() {
  return sampleListSchema.parse(await request("/v1/samples"));
}

export async function getSample(sampleId: string) {
  return sampleSchema.parse(await request(`/v1/samples/${sampleId}`));
}

export async function createSample(body: SampleRequest) {
  return sampleSchema.parse(
    await request("/v1/samples", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  );
}

export async function deleteSample(sampleId: string) {
  return request(`/v1/samples/${sampleId}`, { method: "DELETE" });
}

export async function listSampleClips(sourceId: string, offset = 0) {
  return sampleClipListSchema.parse(
    await request(
      `/v1/sources/${sourceId}/sample-clips?limit=100&offset=${offset}`,
    ),
  );
}

export async function getSampleVideo(
  sampleId: string,
  range: string | null,
  signal?: AbortSignal,
) {
  const headers = new Headers({ accept: "video/mp4" });
  if (range) headers.set("range", range);
  if (environment.WORKFLOW_SERVICE_TOKEN)
    headers.set("x-greenlight-token", environment.WORKFLOW_SERVICE_TOKEN);
  return fetch(
    new URL(`/v1/samples/${sampleId}/video`, environment.WORKFLOW_SERVICE_URL),
    {
      headers,
      cache: "no-store",
      signal,
    },
  );
}
