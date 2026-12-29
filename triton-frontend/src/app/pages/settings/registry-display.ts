export function registryName(host: string): string {
  const providers: Record<string, string> = {
    "ghcr.io": "GitHub Container Registry",
    "docker.io": "Docker Hub",
    "index.docker.io": "Docker Hub",
    "registry-1.docker.io": "Docker Hub",
    "nvcr.io": "NVIDIA NGC",
    "registry.gitlab.com": "GitLab Container Registry",
  };
  return Object.hasOwn(providers, host) ? providers[host] : host;
}
