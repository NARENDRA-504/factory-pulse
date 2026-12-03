"""Basic console UI for the same protected chatbot used by FactoryPulse."""
import getpass
import httpx
from src.rag_pipeline import ask, call_backend, BackendUnavailable


def main():
    token = None
    try:
        account = call_backend('POST', '/api/v1/auth/login', payload={
            'work_id': input('Employee ID: ').strip(), 'password': getpass.getpass('Password: ')})
        token = account['access_token']
        machine = input('Machine ID (for example MCH-001; blank for guidance): ').strip() or None
        use_ai = input('Use the configured Gemini service for answers? [y/N]: ').lower() == 'y'
        history = []
        print('Type exit to finish; /machine to change scope and clear history.')
        while True:
            question = input('You: ').strip()
            if question.lower() == 'exit':
                break
            if question == '/machine':
                machine = input('Machine ID: ').strip() or None
                history.clear()
                continue
            if not question:
                continue
            result = ask(question, token, machine, use_ai, history)
            print('FactoryPulse:', result.get('generated_analysis') or result['answer'])
            print('Evidence:', result.get('evidence_source', 'See source details'))
            for source in result.get('sources', []):
                print(f"  [{source['id']}] {source.get('title', '')}")
            history = (history + [question])[-4:]
    except (httpx.HTTPError, BackendUnavailable, ValueError, EOFError, KeyboardInterrupt):
        print('\nCould not complete the request. Check the API, session and machine permissions. No credentials are printed.')
    finally:
        if token:
            try:
                call_backend('POST', '/api/v1/auth/logout', token)
            except (httpx.HTTPError, BackendUnavailable):
                print('Sign-out could not reach the API; the server session will expire normally.')


if __name__ == '__main__':
    main()
