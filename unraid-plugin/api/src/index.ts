import { execFile } from "node:child_process";
import { readFile } from "node:fs/promises";
import { promisify } from "node:util";

import { Module } from "@nestjs/common";
import {
    Field,
    Float,
    Int,
    ObjectType,
    Query,
    Resolver,
} from "@nestjs/graphql";

import {
    AuthAction,
    Resource,
    UsePermissions,
} from "@unraid/shared/use-permissions.directive.js";

const execFileAsync = promisify(execFile);

const SCRUB_SCRIPT = "/usr/local/emhttp/plugins/rotshield/scripts/scrub.sh";

const RESULTS_FILE = "/boot/config/plugins/rotshield/results.json";

@ObjectType()
class RotShieldCounters {
    @Field(() => Float, { nullable: true })
    sectorsChecked?: number;

    @Field(() => Float, { nullable: true })
    sectorsOk?: number;

    @Field(() => Float, { nullable: true })
    sectorsMismatch?: number;

    @Field(() => Float, { nullable: true })
    sectorsStale?: number;

    @Field(() => Float, { nullable: true })
    sectorsNoCsum?: number;

    @Field(() => Float, { nullable: true })
    sectorsReadError?: number;

    @Field(() => Float, { nullable: true })
    staleCsumBranches?: number;

    @Field(() => Float, { nullable: true })
    isolationTruncated?: number;

    @Field(() => Float, { nullable: true })
    bytesChecked?: number;

    @Field(() => Float, { nullable: true })
    metadataHeaderErrors?: number;

    @Field(() => Float, { nullable: true })
    metadataMirrorMismatches?: number;

    @Field(() => Float, { nullable: true })
    metadataReadErrors?: number;

    @Field(() => Float, { nullable: true })
    recovered?: number;

    @Field(() => Float, { nullable: true })
    failed?: number;

    @Field(() => Float, { nullable: true })
    skipped?: number;

    @Field(() => Float, { nullable: true })
    notFrozen?: number;

    @Field(() => Float, { nullable: true })
    readbackFailed?: number;

    @Field(() => Float, { nullable: true })
    notCorrupt?: number;

    @Field(() => Float, { nullable: true })
    deduped?: number;

    @Field(() => Boolean, { nullable: true })
    thawFailed?: boolean;

    @Field(() => Boolean, { nullable: true })
    repairedWhileMounted?: boolean;

    @Field(() => Boolean, { nullable: true })
    recovery?: boolean;

    @Field(() => Float, { nullable: true })
    progressTotal?: number;

    @Field(() => Float, { nullable: true })
    progressDone?: number;

    @Field(() => Float, { nullable: true })
    progressPct?: number;
}

@ObjectType()
class RotShieldLive {
    @Field(() => String)
    device!: string;

    @Field(() => String, { nullable: true })
    diskId?: string;

    @Field(() => String)
    state!: string;

    @Field(() => RotShieldCounters)
    counters!: RotShieldCounters;
}

@ObjectType()
class RotShieldResult {
    @Field(() => String)
    diskId!: string;

    @Field(() => String)
    device!: string;

    @Field(() => Int)
    arraySlot!: number;

    @Field(() => String)
    startedAt!: string;

    @Field(() => String)
    finishedAt!: string;

    @Field(() => String)
    outcome!: string;

    @Field(() => Int, { nullable: true })
    exitCode!: number | null;

    @Field(() => Boolean)
    repairEnabled!: boolean;

    @Field(() => RotShieldCounters, { nullable: true })
    counters!: RotShieldCounters | null;
}

@ObjectType()
class RotShieldStatus {
    @Field(() => Boolean)
    running!: boolean;

    @Field(() => RotShieldLive, { nullable: true })
    live!: RotShieldLive | null;

    @Field(() => [RotShieldResult])
    results!: RotShieldResult[];
}

function parseStatus(text: string): Record<string, string> {
    const values: Record<string, string> = {};

    for (const line of text.split("\n")) {
        const separator = line.indexOf("=");

        if (separator <= 0) continue;

        values[line.slice(0, separator)] = line.slice(separator + 1).trim();
    }

    return values;
}

function parseCounters(values: Record<string, unknown>): RotShieldCounters {
    const counters: Record<string, number | boolean> = {};

    const booleanFields = new Set([
        "thaw_failed",
        "repaired_while_mounted",
        "recovery",
    ]);

    for (const [key, value] of Object.entries(values)) {
        if (typeof value !== "number" && typeof value !== "string") continue;

        if (typeof value === "string" && !value.trim()) continue;

        const number = Number(value);

        if (!Number.isFinite(number)) continue;

        const field = key.replace(/_([a-z])/g, (_, letter: string) =>
            letter.toUpperCase(),
        );

        if (booleanFields.has(key)) {
            if (number === 0 || number === 1) {
                counters[field] = number === 1;
            }
        } else {
            counters[field] = number;
        }
    }

    return counters;
}

async function scrubCommand(...args: string[]): Promise<string> {
    const { stdout } = await execFileAsync(SCRUB_SCRIPT, args, {
        timeout: 5000,
    });

    return stdout.trim();
}

async function readLive(): Promise<RotShieldLive | null> {
    const values = parseStatus(await scrubCommand("status"));

    if (!values.device || !values.state) {
        return null;
    }

    let diskId: string | undefined;

    try {
        diskId = (await scrubCommand("disk-id", values.device)) || undefined;
    } catch {
        // Live counters remain useful if identity resolution fails.
    }

    return {
        device: values.device,
        diskId,
        state: values.state,
        counters: parseCounters(values),
    };
}

interface StoredResult {
    device: string;
    array_slot: number;
    started_at: string;
    finished_at: string;
    outcome: string;
    exit_code: number | null;
    repair_enabled: boolean;
    counters: Record<string, unknown> | null;
}

interface StoredResults {
    schema_version: number;
    disks: Record<string, StoredResult>;
}

async function readResults(): Promise<RotShieldResult[]> {
    let text: string;

    try {
        text = await readFile(RESULTS_FILE, "utf8");
    } catch (error) {
        if ((error as NodeJS.ErrnoException).code === "ENOENT") {
            return [];
        }

        throw error;
    }

    const data = JSON.parse(text) as StoredResults;

    if (
        data.schema_version !== 1 ||
        !data.disks ||
        typeof data.disks !== "object" ||
        Array.isArray(data.disks)
    ) {
        throw new Error("Invalid or unsupported RotShield results schema");
    }

    return Object.entries(data.disks)
        .map(([diskId, result]) => ({
            diskId,
            device: result.device,
            arraySlot: result.array_slot,
            startedAt: result.started_at,
            finishedAt: result.finished_at,
            outcome: result.outcome,
            exitCode: result.exit_code,
            repairEnabled: result.repair_enabled,
            counters:
                result.counters === null
                    ? null
                    : parseCounters(result.counters),
        }))
        .sort((a, b) => a.arraySlot - b.arraySlot);
}

@Resolver()
class RotShieldResolver {
    @Query(() => RotShieldStatus)
    @UsePermissions({
        action: AuthAction.READ_ANY,
        resource: Resource.SERVICES,
    })
    async rotshield(): Promise<RotShieldStatus> {
        const status = await scrubCommand("running");

        if (status !== "0" && status !== "1") {
            throw new Error("Unexpected RotShield status");
        }

        const running = status === "1";

        const [live, results] = await Promise.all([
            running ? readLive() : Promise.resolve(null),
            readResults(),
        ]);

        return { running, live, results };
    }
}

@Module({
    providers: [RotShieldResolver],
})
export class ApiModule {}

export const adapter = "nestjs";
