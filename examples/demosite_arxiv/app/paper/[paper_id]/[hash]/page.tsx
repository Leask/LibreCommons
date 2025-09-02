import { redirect } from 'next/navigation'

type PageProps = {
  params: Promise<{ paper_id: string; hash: string }>
}

export default async function RedirectPaperCanonicalRoute({ params }: PageProps) {
  const { paper_id } = await params
  redirect(`/paper/${paper_id}`)
}
