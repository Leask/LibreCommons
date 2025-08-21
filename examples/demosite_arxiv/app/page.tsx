import { Metadata } from 'next';
import { HomeContent } from './HomeContent';

export const metadata: Metadata = {
  title: 'arXiv Search',
};

export default function HomePage() {
  return <HomeContent />;
}