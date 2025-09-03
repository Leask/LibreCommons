import fs from 'fs';
import path from 'path';

type CacheEntry<T> = {
  value: T;
  expiresAt: number; // epoch ms
};

/**
 * Simple in-memory LRU-ish cache with optional disk persistence.
 * - Process-local Map with TTL eviction on access
 * - On startup, tries to load persisted entries (not guaranteed in serverless)
 * - On set, schedules a debounced persist to disk
 */
export class PersistentCache<T = unknown> {
  private store = new Map<string, CacheEntry<T>>();
  private maxEntries: number;
  private persistFile: string;
  private persistTimer: NodeJS.Timeout | null = null;

  constructor(options?: { maxEntries?: number; namespace?: string }) {
    this.maxEntries = options?.maxEntries ?? 200;
    const ns = options?.namespace ?? 'arxiv-feed';
    const cacheDir = path.join(process.cwd(), '.next', 'cache');
    if (!fs.existsSync(cacheDir)) {
      try { fs.mkdirSync(cacheDir, { recursive: true }); } catch {}
    }
    this.persistFile = path.join(cacheDir, `${ns}.json`);
    this.loadFromDisk();
  }

  private loadFromDisk() {
    try {
      if (fs.existsSync(this.persistFile)) {
        const raw = fs.readFileSync(this.persistFile, 'utf8');
        const data = JSON.parse(raw) as Record<string, CacheEntry<T>>;
        const now = Date.now();
        for (const [k, v] of Object.entries(data)) {
          if (v && typeof v.expiresAt === 'number' && v.expiresAt > now) {
            this.store.set(k, v);
          }
        }
      }
    } catch {
      // ignore corrupt file
    }
  }

  private schedulePersist() {
    if (this.persistTimer) return;
    this.persistTimer = setTimeout(() => {
      try {
        const obj: Record<string, CacheEntry<T>> = {};
        for (const [k, v] of this.store.entries()) {
          obj[k] = v;
        }
        fs.writeFileSync(this.persistFile, JSON.stringify(obj));
      } catch {}
      this.persistTimer = null;
    }, 150);
  }

  private ensureSizeLimit() {
    const extra = this.store.size - this.maxEntries;
    if (extra > 0) {
      const keys = Array.from(this.store.keys());
      for (let i = 0; i < extra; i++) {
        this.store.delete(keys[i]);
      }
    }
  }

  get(key: string): T | null {
    const ent = this.store.get(key);
    if (!ent) return null;
    if (ent.expiresAt < Date.now()) {
      this.store.delete(key);
      this.schedulePersist();
      return null;
    }
    // touch: move to end
    this.store.delete(key);
    this.store.set(key, ent);
    return ent.value;
  }

  set(key: string, value: T, ttlMs: number) {
    const expiresAt = Date.now() + ttlMs;
    this.store.set(key, { value, expiresAt });
    this.ensureSizeLimit();
    this.schedulePersist();
  }
}

// Shared singleton for feed/search caching
export const feedCache = new PersistentCache<any>({ maxEntries: 300, namespace: 'arxiv-feed' });

