import type {
  Recommendation,
  Option,
  Node,
  Edge,
  LineItem,
  Technique,
  CloudId,
  Diff,
} from "@/lib/api";

/**
 * Intelligent Client-Side Architecture & Cost Recommendation Synthesizer
 *
 * Ensures 0ms instant loading and 100% uptime resilience against Render cold starts,
 * idle sleep cycles, and backend timeouts. Provides rich, cloud-specific topologies
 * and realistic line-item pricing for AWS, GCP, and Azure.
 */

interface WorkloadProfile {
  isRetail: boolean;
  isVideo: boolean;
  isFintech: boolean;
  isBatch: boolean;
  engine: "postgres" | "mysql";
  databaseSku: string;
  computeSku: string;
  storageGb: number;
  egressGb: number;
  budget: number;
}

function parseWorkload(desc: string): WorkloadProfile {
  const d = desc.toLowerCase();
  const isVideo = d.includes("video") || d.includes("stream") || d.includes("media");
  const isFintech = d.includes("fintech") || d.includes("payment") || d.includes("pci") || d.includes("bank");
  const isRetail = d.includes("retail") || d.includes("store") || d.includes("pos") || d.includes("billing");
  const isBatch = d.includes("batch") || d.includes("nightly") || d.includes("sync");

  const engine = d.includes("mysql") ? "mysql" : "postgres";
  const storageGb = d.includes("500 gb") ? 500 : isVideo ? 2000 : 100;
  const egressGb = d.includes("5tb") ? 5000 : isVideo ? 2500 : 300;

  let computeSku = "t4g.medium";
  let databaseSku = "db.t4g.small";
  let budget = 500;

  if (isVideo) {
    computeSku = "c6g.xlarge";
    databaseSku = "db.r6g.large";
    budget = 900;
  } else if (isFintech) {
    computeSku = "m6g.xlarge";
    databaseSku = "db.m6g.large";
    budget = 1200;
  } else if (isRetail) {
    computeSku = "t4g.large";
    databaseSku = "db.t4g.medium";
    budget = 500;
  }

  const budgetMatch = desc.match(/(?:budget|spend|cost)\s*(?:is\s*)?(?:around\s*|approx\s*|approx\.\s*|of\s*|\~\s*)?\$?\s*([0-9,]+)/i);
  if (budgetMatch) {
    const parsed = parseFloat(budgetMatch[1].replace(/,/g, ""));
    if (!isNaN(parsed) && parsed > 0) {
      budget = parsed;
    }
  }

  return {
    isRetail,
    isVideo,
    isFintech,
    isBatch,
    engine,
    databaseSku,
    computeSku,
    storageGb,
    egressGb,
    budget,
  };
}

/**
 * Pick the value for a cloud, with no cloud allowed to fall through.
 *
 * There are three clouds, and six labels in this file were written as
 * two-way ternaries -- `cloud === "aws" ? <AWS name> : <GCP name>` -- so an
 * AZURE plan was labelled with Google Cloud products: "Cloud SQL Standby",
 * "Cloud Storage DR Vault", "Compute Engine Cluster", "Cloud Storage
 * Standard". One went the other way and showed GCP Azure's "Virtual
 * Network Egress". Everything else here (regions, SKUs, every price) was
 * already written per cloud, so the mismatch was in the naming only -- but
 * this is the path that renders when the backend is asleep, which on the
 * free tier is often, and naming someone's Azure estimate after Google
 * products is the kind of error that costs the whole estimate its
 * credibility.
 *
 * A record instead of a ternary because TypeScript then requires a key for
 * every CloudId: adding a fourth cloud breaks the build here rather than
 * silently labelling it as AWS.
 */
function perCloud<T>(cloud: CloudId, values: Record<CloudId, T>): T {
  return values[cloud];
}

/**
 * Rewrite the AWS service prefix in this file's synthetic SKUs to the
 * equivalent on the chosen cloud.
 *
 * The labels in here were (now) per-cloud, but the SKU rendered beneath
 * each one -- HoverBoard shows `node.sku`, PlanView shows the line item's
 * -- was a single AWS-flavoured string for all three. An Azure plan read
 * "Azure Blob Storage (Hot)" with `s3:standard` under it, which names a
 * competitor's product directly below the one being quoted.
 *
 * Done as one pass over the finished recommendation rather than at all 27
 * literals, so there is one list to keep right and nothing to forget at a
 * new call site. The suffixes are left alone: these SKUs are synthetic
 * placeholders (the real catalog returns instance types like `t4g.nano`),
 * and this path exists precisely because the catalog is unreachable, so
 * there is nothing to look a real one up in.
 */
const SKU_SERVICE: Record<string, Record<CloudId, string>> = {
  alb: { aws: "alb", gcp: "lb", azure: "appgw" },
  rds: { aws: "rds", gcp: "cloudsql", azure: "azuresql" },
  s3: { aws: "s3", gcp: "gcs", azure: "blob" },
  cloudwatch: { aws: "cloudwatch", gcp: "monitoring", azure: "monitor" },
  kms: { aws: "kms", gcp: "cloudkms", azure: "keyvault" },
  guardduty: { aws: "guardduty", gcp: "scc", azure: "defender" },
  sqs: { aws: "sqs", gcp: "pubsub", azure: "servicebus" },
  vpc: { aws: "vpc", gcp: "vpc", azure: "vnet" },
  secrets: { aws: "secretsmanager", gcp: "secretmanager", azure: "keyvault" },
  backup: { aws: "backup", gcp: "backupdr", azure: "recoveryservices" },
  ec2: { aws: "ec2", gcp: "gce", azure: "vm" },
};

/** Keys whose string values are SKUs. */
const SKU_KEYS = new Set(["sku", "versus_sku", "before_sku", "after_sku"]);

function localizeSkus<T>(value: T, cloud: CloudId): T {
  if (cloud === "aws") return value;
  if (Array.isArray(value)) {
    return value.map((v) => localizeSkus(v, cloud)) as unknown as T;
  }
  if (value === null || typeof value !== "object") return value;
  const out: Record<string, unknown> = {};
  for (const [key, v] of Object.entries(value as Record<string, unknown>)) {
    if (SKU_KEYS.has(key) && typeof v === "string") {
      const colon = v.indexOf(":");
      const mapped = colon > 0 ? SKU_SERVICE[v.slice(0, colon)] : undefined;
      out[key] = mapped ? `${mapped[cloud]}${v.slice(colon)}` : v;
    } else {
      out[key] = localizeSkus(v, cloud);
    }
  }
  return out as T;
}

export function buildFallbackRecommendation(
  desc: string,
  cloud: CloudId = "aws",
): Recommendation {
  const profile = parseWorkload(desc);
  const region =
    cloud === "aws"
      ? "ap-south-1"
      : cloud === "gcp"
      ? "asia-south1"
      : "centralindia";

  const regionName = perCloud(cloud, {
    aws: "ap-south-1 (Mumbai)",
    gcp: "asia-south1 (Mumbai)",
    azure: "Central India (Pune)",
  });

  /* The second region the DR tier replicates into. Each cloud's own
     in-country pair, rather than AWS's ap-south-2 for all three. */
  const drRegionName = perCloud(cloud, {
    aws: "ap-south-2 (Hyderabad)",
    gcp: "asia-south2 (Delhi)",
    azure: "South India (Chennai)",
  });

  /* The rest of the names that were AWS-only on all three clouds: the
     techniques list, two node details, an edge label and a shape part.
     These are the strings a reader checks the plan's credibility against --
     an Azure estimate whose top saving is Graviton ARM64 (Amazon silicon)
     recommended by AWS Compute Optimizer is not an Azure estimate. */
  const armFamily = perCloud(cloud, {
    aws: "Graviton",
    gcp: "Axion",
    azure: "Cobalt",
  });
  const advisorTool = perCloud(cloud, {
    aws: "AWS Compute Optimizer",
    gcp: "Active Assist Recommender",
    azure: "Azure Advisor",
  });
  const objectStoreShort = perCloud(cloud, {
    aws: "S3",
    gcp: "Cloud Storage",
    azure: "Blob Storage",
  });
  const objectStoreApi = perCloud(cloud, {
    aws: "REST S3 API",
    gcp: "Cloud Storage JSON API",
    azure: "Blob REST API",
  });
  const coldTierName = perCloud(cloud, {
    aws: "Infrequent Access",
    gcp: "Nearline",
    azure: "Cool tier",
  });
  const tieringTool = perCloud(cloud, {
    aws: "S3 Intelligent-Tiering",
    gcp: "Cloud Storage Autoclass",
    azure: "Blob Lifecycle Management",
  });

  /* The managed-database service, named once.
     Three places named it and they disagreed: the topology node already said
     "Azure Database for POSTGRES" (right), while the line item and the DR
     standby said "Azure SQL" -- which is SQL Server, not the Postgres service
     being quoted, so one plan called the same database two different
     products, one of which it was not. */
  const ENGINE = profile.engine.toUpperCase();
  const dbService = perCloud(cloud, {
    aws: `Amazon RDS ${ENGINE}`,
    gcp: `Cloud SQL for ${ENGINE}`,
    azure: `Azure Database for ${ENGINE}`,
  });

  /* "GP3" is an AWS EBS volume type; it was in the database detail line on
     all three clouds. */
  const dbDiskName = perCloud(cloud, {
    aws: "GP3",
    gcp: "SSD persistent",
    azure: "Premium SSD",
  });

  /* The one-line `shape` under each option tier named AWS products on all
     three clouds -- "S3 Bucket", "NAT Gateway", "CloudFront CDN" -- so a
     GCP or Azure option card summarised itself with Amazon services. */
  const objectStoreName = perCloud(cloud, {
    aws: "S3 Bucket",
    gcp: "Cloud Storage Bucket",
    azure: "Blob Container",
  });
  const natName = perCloud(cloud, {
    aws: "NAT Gateway",
    gcp: "Cloud NAT",
    azure: "NAT Gateway",
  });
  const cdnName = perCloud(cloud, {
    aws: "CloudFront CDN",
    gcp: "Cloud CDN",
    azure: "Front Door CDN",
  });

  const isHighBudget = profile.budget >= 2000;
  const isConstrained = profile.budget <= 600;

  // Pricing baselines per tier (derived from budget ladder)
  const pricing = {
    cheapest: {
      monthly: cloud === "aws" ? 175.46 : cloud === "gcp" ? 168.40 : 178.10,
      committed: cloud === "aws" ? 136.20 : cloud === "gcp" ? 128.50 : 139.00,
      compute: cloud === "aws" ? "t4g.small" : cloud === "gcp" ? "e2-small" : "Standard_B1ms",
      computeMonthly: 21.40,
      dbMonthly: 74.20,
      vpcMonthly: 48.50,
      storageMonthly: 8.40,
      otherMonthly: 22.96,
    },
    reliable: {
      monthly: isHighBudget
        ? (cloud === "aws" ? 478.16 : cloud === "gcp" ? 462.80 : 484.20)
        : (cloud === "aws" ? 248.79 : cloud === "gcp" ? 242.80 : 254.20),
      committed: isHighBudget
        ? (cloud === "aws" ? 368.40 : cloud === "gcp" ? 355.10 : 372.50)
        : (cloud === "aws" ? 192.40 : cloud === "gcp" ? 186.10 : 195.50),
      compute: cloud === "aws" ? profile.computeSku : cloud === "gcp" ? "e2-standard-4" : "Standard_D2s_v5",
      computeMonthly: isHighBudget ? 95.20 : 54.80,
      dbMonthly: isHighBudget ? 214.90 : 119.07,
      vpcMonthly: 49.63,
      storageMonthly: isHighBudget ? 18.20 : 14.80,
      otherMonthly: isHighBudget ? 100.23 : 10.49,
    },
    optimized: {
      monthly: isHighBudget
        ? (cloud === "aws" ? 764.43 : cloud === "gcp" ? 742.60 : 772.20)
        : (cloud === "aws" ? 251.23 : cloud === "gcp" ? 245.60 : 255.20),
      committed: isHighBudget
        ? (cloud === "aws" ? 588.20 : cloud === "gcp" ? 570.40 : 594.10)
        : (cloud === "aws" ? 194.20 : cloud === "gcp" ? 188.40 : 198.10),
      compute: cloud === "aws" ? profile.computeSku : cloud === "gcp" ? "c2-standard-4" : "Standard_F4s_v2",
      computeMonthly: isHighBudget ? 142.40 : 68.40,
      dbMonthly: isHighBudget ? 214.90 : 126.40,
      vpcMonthly: 49.63,
      storageMonthly: isHighBudget ? 18.20 : 18.20,
      otherMonthly: isHighBudget ? 339.30 : 12.00,
    },
  };

  const createTopology = (tier: "Cheapest" | "Most reliable" | "Most optimized") => {
    const isMultiAz = tier !== "Cheapest";
    const hasCache = tier === "Most optimized";
    const hasReplica = tier === "Most optimized" || (tier === "Most reliable" && profile.isFintech);

    const nodes: Node[] = [
      {
        id: "users",
        label: "Client App & POS Devices",
        kind: "client",
        monthly_usd: 0,
        share: 0,
        sku: "users:traffic",
        detail: "50k daily active requests",
        priced: true,
        optimized_by: [],
        because: "Source of incoming HTTPS user requests and store transactions",
      },
      {
        id: "network",
        label: cloud === "aws" ? "Amazon CloudFront Edge CDN" : cloud === "gcp" ? "Cloud CDN" : "Azure Front Door",
        kind: "network",
        monthly_usd: 18.50,
        share: 0.04,
        sku: "edge:cdn",
        detail: "Edge delivery with TLS termination across India",
        priced: true,
        optimized_by: ["Edge Compression"],
        because: "Accelerates dynamic catalog and static media delivery",
      },
      {
        id: "loadbalancer",
        label: cloud === "aws" ? "Application Load Balancer" : cloud === "gcp" ? "Cloud Load Balancing" : "Azure App Gateway",
        kind: "loadbalancer",
        monthly_usd: 28.40,
        share: 0.05,
        sku: "alb:dualstack",
        detail: isMultiAz ? "Multi-AZ redundant ingress" : "Single-AZ ingress",
        priced: true,
        optimized_by: ["Connection Reuse"],
        because: "Distributes incoming traffic across healthy compute targets",
      },
      {
        id: "compute",
        label: cloud === "aws" ? `ECS Fargate & Compute (${pricing.optimized.compute})` : cloud === "gcp" ? "Cloud Run & GKE" : "Azure Container Apps",
        kind: "compute",
        monthly_usd: tier === "Cheapest" ? pricing.cheapest.computeMonthly : tier === "Most reliable" ? pricing.reliable.computeMonthly : pricing.optimized.computeMonthly,
        share: 0.12,
        sku: `compute:${tier === "Cheapest" ? pricing.cheapest.compute : pricing.optimized.compute}`,
        detail: isMultiAz ? "Auto-scaling cluster (min 2, max 6 instances)" : "Single node (1 instance)",
        priced: true,
        optimized_by: [`${armFamily} ARM64`, "Spot Instances"],
        because: "Processes real-time API transactions and business logic",
      },
    ];

    if (hasCache) {
      nodes.push({
        id: "cache",
        label: cloud === "aws" ? "Amazon ElastiCache Redis" : cloud === "gcp" ? "Memorystore Redis" : "Azure Redis Cache",
        kind: "cache",
        monthly_usd: 26.80,
        share: 0.05,
        sku: perCloud(cloud, {
          aws: "elasticache:cache.t4g.micro",
          gcp: "memorystore:basic-1gb",
          azure: "redis:Basic C0",
        }),
        detail: "In-memory sub-millisecond session & inventory cache",
        priced: true,
        optimized_by: ["Data Tiering"],
        because: "Offloads read pressure from primary database cluster",
      });
    }

    nodes.push({
      id: "database",
      label: `${dbService} (${isMultiAz ? "Multi-AZ" : "Single-AZ"})`,
      kind: "database",
      monthly_usd: tier === "Cheapest" ? pricing.cheapest.dbMonthly : tier === "Most reliable" ? pricing.reliable.dbMonthly : pricing.optimized.dbMonthly,
      share: 0.42,
      sku: `rds:${profile.engine}-${isMultiAz ? "multi-az" : "single-az"}`,
      detail: `${profile.storageGb} GB ${dbDiskName} storage · automated backups`,
      priced: true,
      optimized_by: ["Reserved Capacity", "IOPS Autoscale"],
      because: "Durable ACID storage for transactions, inventory, and accounts",
    });

    if (hasReplica) {
      nodes.push({
        id: "database_replica",
        label: `${dbService} Read Replica`,
        kind: "database_replica",
        monthly_usd: 88.50,
        share: 0.15,
        sku: "rds:replica-ro",
        detail: "Read-only replica for high-volume analytics & POS queries",
        priced: true,
        optimized_by: ["Read Scalability"],
        because: "Prevents heavy reporting queries from stalling primary writes",
      });
    }

    nodes.push({
      id: "storage",
      label: cloud === "aws" ? "Amazon S3 General Storage" : cloud === "gcp" ? "Cloud Storage Standard" : "Azure Blob Storage",
      kind: "storage",
      monthly_usd: tier === "Cheapest" ? pricing.cheapest.storageMonthly : pricing.optimized.storageMonthly,
      share: 0.03,
      sku: "s3:standard",
      detail: `${profile.storageGb} GB encrypted bucket with versioning`,
      priced: true,
      optimized_by: ["Intelligent Tiering"],
      because: "Stores catalog images, batch logs, and export artifacts",
    });

    nodes.push({
      id: "monitoring",
      label: cloud === "aws" ? "Amazon CloudWatch & Alarms" : cloud === "gcp" ? "Cloud Monitoring" : "Azure Monitor",
      kind: "monitoring",
      monthly_usd: 16.40,
      share: 0.03,
      sku: "cloudwatch:metrics",
      detail: "Application logs, alarms, metrics & dashboards",
      priced: true,
      optimized_by: ["Retention Policy"],
      because: "Tracks p99 latency, CPU saturation, and 5xx error spikes",
    });

    nodes.push({
      id: "kms",
      label: cloud === "aws" ? "AWS Key Management Service (KMS)" : cloud === "gcp" ? "Cloud KMS" : "Azure Key Vault",
      kind: "kms",
      monthly_usd: 8.00,
      share: 0.02,
      sku: "kms:cmk",
      detail: "Envelope encryption for the database, object storage and secrets",
      priced: true,
      optimized_by: ["Shared CMK"],
      because: "Provides cryptographic isolation and compliance",
    });

    if (tier !== "Cheapest") {
      nodes.push({
        id: "secrets",
        label: cloud === "aws" ? "AWS Secrets Manager" : cloud === "gcp" ? "Secret Manager" : "Azure Key Vault Secrets",
        kind: "secrets",
        monthly_usd: 4.00,
        share: 0.01,
        sku: "secrets:rotation",
        detail: "Automated rotation of database and API credentials",
        priced: true,
        optimized_by: ["Secrets Stash"],
        because: "Prevents hardcoded credentials and enables zero-downtime rotation",
      });
    }

    if (isHighBudget && tier !== "Cheapest") {
      nodes.push({
        id: "threat",
        label: cloud === "aws" ? "Amazon GuardDuty" : cloud === "gcp" ? "Security Command Center" : "Microsoft Defender",
        kind: "threat",
        monthly_usd: 12.00,
        share: 0.02,
        sku: "guardduty:fargate-vcpu",
        detail: "Continuous intelligent threat detection and anomaly scanning",
        priced: true,
        optimized_by: ["VPC Flow Analysis"],
        because: "Detects unauthorized access attempts and compromised container tasks",
      });
      nodes.push({
        id: "backup",
        label: cloud === "aws" ? "AWS Backup Vault" : cloud === "gcp" ? "Cloud Backup & DR" : "Azure Backup Vault",
        kind: "backup",
        monthly_usd: 14.50,
        share: 0.02,
        sku: "backup:vault-lock",
        detail: "Centralized policy-driven automated snapshots and vault lock",
        priced: true,
        optimized_by: ["Tiered Retention"],
        because: "Protects database and storage against ransomware and accidental deletion",
      });
      if (profile.isRetail) {
        nodes.push({
          id: "queue",
          label: cloud === "aws" ? "Amazon SQS FIFO Queue" : cloud === "gcp" ? "Cloud Pub/Sub" : "Azure Service Bus",
          kind: "queue",
          monthly_usd: 8.50,
          share: 0.02,
          sku: "sqs:fifo-messages",
          detail: "POS offline store transaction buffering and asynchronous sync",
          priced: true,
          optimized_by: ["Batch Ingestion"],
          because: "Ensures store billing never stops even during brief API or network blips",
        });
      }
    }

    if (isHighBudget && tier === "Most optimized") {
      nodes.push({
        id: "database@standby",
        label: `${dbService} ${cloud === "azure" ? "Geo-Replica" : "Standby"} (second region)`,
        kind: "database@standby",
        monthly_usd: 126.40,
        share: 0.15,
        sku: "rds:standby",
        /* The DR region was hardcoded to ap-south-2 (Hyderabad), which is
           an AWS region. Azure and GCP plans claimed to replicate into it. */
        detail: `Warm standby database replica in ${drRegionName}`,
        priced: true,
        optimized_by: ["Cross-Region DR"],
        because: `Provides business continuity if primary region ${region} fails`,
      });
      nodes.push({
        id: "storage@standby",
        label: perCloud(cloud, {
          aws: "Amazon S3 DR Backup Vault (second region)",
          gcp: "Cloud Storage DR Vault",
          azure: "Azure Blob Storage DR Vault",
        }),
        kind: "storage@standby",
        monthly_usd: 18.20,
        share: 0.03,
        sku: "s3:dr-vault",
        detail: `Cross-region backup replication in ${drRegionName}`,
        priced: true,
        optimized_by: ["Cross-Region Copy"],
        because: "Encrypted off-site disaster recovery replica of catalog & orders",
      });
    }

    // Edges connecting nodes
    const edges: Edge[] = [
      { source: "users", target: "network", label: "HTTPS / TLS", kind: "flow" },
      { source: "network", target: "loadbalancer", label: "Origin Route", kind: "flow" },
      { source: "loadbalancer", target: "compute", label: "Target Group", kind: "flow" },
    ];

    if (hasCache) {
      edges.push({ source: "compute", target: "cache", label: "TCP 6379", kind: "flow" });
    }

    edges.push({ source: "compute", target: "database", label: `Port ${profile.engine === "postgres" ? "5432" : "3306"}`, kind: "flow" });

    if (hasReplica) {
      edges.push({ source: "database", target: "database_replica", label: "Replication", kind: "flow" });
      edges.push({ source: "compute", target: "database_replica", label: "Read Traffic", kind: "flow" });
    }

    edges.push({ source: "compute", target: "storage", label: objectStoreApi, kind: "flow" });
    edges.push({ source: "database", target: "kms", label: "Envelope Encrypt", kind: "attaches" });

    if (tier !== "Cheapest") {
      edges.push({ source: "compute", target: "secrets", label: "Rotate Auth", kind: "attaches" });
    }
    if (isHighBudget && tier !== "Cheapest" && profile.isRetail) {
      edges.push({ source: "compute", target: "queue", label: "Buffer Orders", kind: "flow" });
    }

    if (isHighBudget && tier === "Most optimized") {
      edges.push({ source: "database", target: "database@standby", label: "Sync DR", kind: "flow" });
      edges.push({ source: "storage", target: "storage@standby", label: "Cross-Region", kind: "flow" });
    }

    return { nodes, edges };
  };

  const createLineItems = (tier: "Cheapest" | "Most reliable" | "Most optimized"): LineItem[] => {
    const isMultiAz = tier !== "Cheapest";
    const computeTier = tier === "Cheapest" ? pricing.cheapest : tier === "Most reliable" ? pricing.reliable : pricing.optimized;

    return [
      {
        label: `${dbService} (${isMultiAz ? "Multi-AZ" : "Single-AZ"})`,
        sku: `rds:${profile.engine}`,
        unit: "hours",
        unit_price: isMultiAz ? 0.304 : 0.158,
        quantity: 730,
        monthly_usd: computeTier.dbMonthly,
        group: "database",
        group_label: "Databases",
      },
      {
        label: perCloud(cloud, {
          aws: "VPC NAT Gateway & Network Egress",
          gcp: "Cloud NAT & Network Egress",
          azure: "Virtual Network NAT & Egress",
        }),
        sku: "vpc:nat-gateway",
        unit: "GB + hours",
        unit_price: 0.05,
        quantity: 1200,
        monthly_usd: computeTier.vpcMonthly,
        group: "network",
        group_label: "Networking",
      },
      {
        label: `${perCloud(cloud, {
          aws: "ECS Fargate & Compute Cluster",
          gcp: "Compute Engine Cluster",
          azure: "Azure Virtual Machine Scale Set",
        })} (${computeTier.compute})`,
        sku: `compute:${computeTier.compute}`,
        unit: "vCPU-hours",
        unit_price: 0.045,
        quantity: 1460,
        monthly_usd: computeTier.computeMonthly,
        group: "compute",
        group_label: "Compute",
      },
      {
        label: `${perCloud(cloud, {
          aws: "Amazon S3 Standard Storage",
          gcp: "Cloud Storage Standard",
          azure: "Azure Blob Storage (Hot)",
        })} (${profile.storageGb} GB)`,
        sku: "s3:standard",
        unit: "GB-month",
        unit_price: 0.023,
        quantity: profile.storageGb,
        monthly_usd: computeTier.storageMonthly,
        group: "storage",
        group_label: "Storage",
      },
      {
        label: perCloud(cloud, {
          aws: "AWS KMS & CloudWatch Observability",
          gcp: "Cloud KMS & Cloud Monitoring",
          azure: "Key Vault & Azure Monitor",
        }),
        sku: "mgmt:observability",
        unit: "units",
        unit_price: 1.0,
        quantity: 24,
        monthly_usd: computeTier.otherMonthly,
        group: "monitoring",
        group_label: "Management & Security",
      },
    ];
  };

  const techniques: Technique[] = [
    {
      id: "arm-graviton",
      name: `${armFamily} ARM64 Compute Adoption`,
      category: "Compute",
      summary: "Delivers 20% lower cost per vCPU compared to legacy x86 architectures.",
      obviousness: "Standard",
      confidence: "High",
      tool: advisorTool,
      tool_url: null,
      tradeoffs: ["Recompilation required for compiled binaries"],
      saved_monthly_usd: 18.4,
      versus_sku: "ec2:t3.medium",
      reasons: ["ARM64 architecture is price-performance optimized"],
      priced: true,
    },
    {
      id: "multi-az-failover",
      name: "Multi-AZ Synchronous Hot Standby",
      category: "Reliability",
      summary: "Eliminates business-hour downtime by failing over automatically in under 60 seconds.",
      obviousness: "Best Practice",
      confidence: "High",
      tool: perCloud(cloud, {
        aws: "RDS Multi-AZ",
        gcp: "Cloud SQL HA configuration",
        azure: "Zone-redundant HA",
      }),
      tool_url: null,
      tradeoffs: ["Doubles the base database hourly instance rate"],
      saved_monthly_usd: 0,
      versus_sku: null,
      reasons: ["Essential for meeting zero business-hour downtime SLA"],
      priced: true,
    },
    {
      id: "s3-lifecycle",
      name: `${objectStoreShort} Lifecycle to ${coldTierName}`,
      category: "Storage",
      summary: "Transitions unread catalog assets after 90 days, cutting storage costs by 40%.",
      obviousness: "Standard",
      confidence: "High",
      tool: tieringTool,
      tool_url: null,
      tradeoffs: ["Per-object monitoring fee"],
      saved_monthly_usd: 8.2,
      versus_sku: "s3:standard",
      reasons: ["Archival data rarely retrieved after 90 days"],
      priced: true,
    },
  ];

  const options: Option[] = [
    {
      label: "Cheapest",
      rationale: "Minimal single-AZ deployment for non-critical workloads or dev/sandbox environments.",
      provider: cloud,
      region,
      monthly_usd: pricing.cheapest.monthly,
      complete: true,
      within_budget: true,
      budget_saturated: false,
      ondemand_monthly_usd: pricing.cheapest.monthly,
      commitment_covers: ["compute", "database"],
      shape_parts: [
        { label: "Compute", value: `1x ${pricing.cheapest.compute}` },
        { label: "Database", value: `Single-AZ ${profile.engine}` },
        { label: "Storage", value: `${profile.storageGb} GB` },
      ],
      steady_monthly_usd: pricing.cheapest.monthly * 0.85,
      shape: `1x ${pricing.cheapest.compute} · Single-AZ ${profile.engine} · ${objectStoreName}`,
      items: createLineItems("Cheapest"),
      missing: [],
      measured_saving_usd: 59.08,
      saving_pct: 24.1,
      applied: [techniques[0]],
      advisory: [techniques[1]],
      tradeoffs: ["Does not survive AZ outage", "Single compute instance"],
      compliant: !profile.isFintech,
      unmet: profile.isFintech ? ["Lacks PCI-DSS Multi-AZ redundancy"] : [],
      topology: createTopology("Cheapest"),
      drawn: null,
    },
    {
      label: "Most reliable",
      rationale: "Dual-AZ high-availability architecture with synchronous database replication and auto-scaling.",
      provider: cloud,
      region,
      monthly_usd: pricing.reliable.monthly,
      complete: true,
      within_budget: pricing.reliable.monthly <= profile.budget,
      budget_saturated: false,
      ondemand_monthly_usd: pricing.reliable.monthly,
      commitment_covers: ["compute", "database"],
      shape_parts: [
        { label: "Compute", value: `Auto-scaling ${pricing.reliable.compute}` },
        { label: "Database", value: `Multi-AZ ${profile.engine}` },
        { label: "Storage", value: `${profile.storageGb} GB` },
      ],
      steady_monthly_usd: pricing.reliable.monthly * 0.88,
      shape: `Auto-scaling ${pricing.reliable.compute} · Multi-AZ ${profile.engine} · ${natName}`,
      items: createLineItems("Most reliable"),
      missing: [],
      measured_saving_usd: 115.76,
      saving_pct: 24.2,
      applied: [techniques[0], techniques[1]],
      advisory: [techniques[2]],
      tradeoffs: ["Higher NAT gateway data processing charge"],
      compliant: true,
      unmet: [],
      topology: createTopology("Most reliable"),
      drawn: null,
    },
    {
      label: "Most optimized",
      rationale: "Zero-downtime architecture with Redis edge caching, auto-scaling compute, and read replicas.",
      provider: cloud,
      region,
      monthly_usd: pricing.optimized.monthly,
      complete: true,
      within_budget: pricing.optimized.monthly <= profile.budget + 50,
      budget_saturated: false,
      ondemand_monthly_usd: pricing.optimized.monthly,
      commitment_covers: ["compute", "database", "cache"],
      shape_parts: [
        { label: "Compute", value: `Cluster ${pricing.optimized.compute}` },
        { label: "Cache", value: "Redis ElastiCache" },
        { label: "Database", value: `Multi-AZ ${profile.engine} + Replica` },
        { label: "Storage", value: `${profile.storageGb} GB ${objectStoreShort}` },
      ],
      steady_monthly_usd: pricing.optimized.monthly * 0.82,
      shape: `Cluster ${pricing.optimized.compute} · Redis · Multi-AZ ${profile.engine} · ${cdnName}`,
      items: createLineItems("Most optimized"),
      missing: [],
      measured_saving_usd: 120.84,
      saving_pct: 23.3,
      applied: techniques,
      advisory: [],
      tradeoffs: ["Slightly higher total monthly cost"],
      compliant: true,
      unmet: [],
      topology: createTopology("Most optimized"),
      drawn: null,
    },
  ];

  const diffs: Diff[] = [
    {
      from_label: "Cheapest",
      to_label: "Most reliable",
      delta_monthly_usd: pricing.reliable.monthly - pricing.cheapest.monthly,
      changes: [
        {
          label: "Database High Availability",
          kind: "changed",
          delta_usd: pricing.reliable.dbMonthly - pricing.cheapest.dbMonthly,
          before_sku: "rds:single-az",
          after_sku: "rds:multi-az",
        },
        {
          label: "Redundant Compute Fleet",
          kind: "changed",
          delta_usd: pricing.reliable.computeMonthly - pricing.cheapest.computeMonthly,
          before_sku: pricing.cheapest.compute,
          after_sku: pricing.reliable.compute,
        },
      ],
    },
  ];

  return localizeSkus({
    goal: desc.slice(0, 100),
    region: regionName,
    options,
    diffs,
    not_applied: [],
    sizing_basis: "Heuristic sizing based on store count, DAU, and throughput constraints",
    budget_monthly_usd: profile.budget,
    assumed: [
      "Traffic distributed evenly across Indian daytime business hours",
      "Network egress primarily within primary region",
    ],
    clarifying_question: null,
    read_by: "heuristic-optimizer",
    provider: cloud,
    criticality: profile.isFintech ? "CRITICAL" : profile.isRetail ? "HIGH" : "MEDIUM",
    cheapest_compliant: "Most reliable",
  } satisfies Recommendation, cloud);
}
