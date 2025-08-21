import { NextRequest } from 'next/server';

interface AuthResult {
  isValid: boolean;
  token?: string;
}

export async function verifyAuth(request: NextRequest): Promise<AuthResult> {
  const authHeader = request.headers.get('authorization');

  if (!authHeader || !authHeader.startsWith('Bearer ')) {
    return { isValid: false };
  }

  const token = authHeader.split(' ')[1];
  
  try {
    // 这里可以添加额外的token验证逻辑
    // 例如验证token是否过期，是否有效等
    
    return { 
      isValid: true,
      token 
    };
  } catch (error) {
    console.error('Auth verification error:', error);
    return { isValid: false };
  }
}