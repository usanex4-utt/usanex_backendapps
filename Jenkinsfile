pipeline {
    agent any

    environment {
        RENDER_DEPLOY_HOOK = 'https://api.render.com/deploy/srv-dbj4730473hc73b4hc6g?key=5pBEpTr3eLI'
        JIRA_BASE_URL      = 'https://usanex.atlassian.net'
        JIRA_ISSUE_KEY     = 'KAN-3'
    }

    options {
        timeout(time: 15, unit: 'MINUTES')
        buildDiscarder(logRotator(numToKeepStr: '5'))
    }

    stages {
        stage('1. Checkout Code') {
            steps {
                echo 'Getting latest code from GitHub...'
                checkout scm
            }
        }

        stage('2. Setup Environment') {
            steps {
                echo 'Setting up Python environment on Windows...'
                bat '''
                    python -m venv .venv
                    .venv\\Scripts\\python.exe -m pip install --upgrade pip
                '''
            }
        }

        stage('3. Install Dependencies') {
            steps {
                echo 'Installing requirements...'
                bat '''
                    .venv\\Scripts\\pip.exe install -r requirements.txt
                '''
            }
        }

        stage('4. Run Tests') {
            steps {
                echo 'Running basic health check tests...'
                bat '''
                    .venv\\Scripts\\python.exe -c "import backend.main; print('App imports successfully!')"
                '''
            }
        }

        stage('5. Deploy to Render') {
            steps {
                echo 'Triggering Render Deployment...'
                bat 'curl --fail -s -X POST "%RENDER_DEPLOY_HOOK%"'
            }
        }
    }

    post {
        success {
            echo '✅ Success! Backend successfully deployed to Render.'
            withCredentials([usernamePassword(credentialsId: 'jira-api-token', usernameVariable: 'JIRA_USER', passwordVariable: 'JIRA_TOKEN')]) {
                bat '''
                    python -c "import json, os, urllib.request, base64; url = os.environ['JIRA_BASE_URL'].rstrip('/') + '/rest/api/3/issue/' + os.environ['JIRA_ISSUE_KEY'] + '/comment'; msg = 'Jenkins Build #' + os.environ['BUILD_NUMBER'] + ' PASSED and deployed to Render.'; payload = json.dumps({'body': {'type': 'doc', 'version': 1, 'content': [{'type': 'paragraph', 'content': [{'type': 'text', 'text': msg}]}]}}).encode('utf-8'); auth = base64.b64encode((os.environ['JIRA_USER'] + ':' + os.environ['JIRA_TOKEN']).encode('utf-8')).decode('ascii'); req = urllib.request.Request(url, data=payload, headers={'Authorization': 'Basic ' + auth, 'Content-Type': 'application/json'}, method='POST'); resp = urllib.request.urlopen(req, timeout=30); print('Jira status:', resp.status)"
                '''
            }
        }
        failure {
            echo '❌ Pipeline Failed. Check the logs above.'
            withCredentials([usernamePassword(credentialsId: 'jira-api-token', usernameVariable: 'JIRA_USER', passwordVariable: 'JIRA_TOKEN')]) {
                bat '''
                    python -c "import json, os, urllib.request, base64; url = os.environ['JIRA_BASE_URL'].rstrip('/') + '/rest/api/3/issue/' + os.environ['JIRA_ISSUE_KEY'] + '/comment'; msg = 'Jenkins Build #' + os.environ['BUILD_NUMBER'] + ' FAILED. Logs: ' + os.environ['BUILD_URL'] + 'console'; payload = json.dumps({'body': {'type': 'doc', 'version': 1, 'content': [{'type': 'paragraph', 'content': [{'type': 'text', 'text': msg}]}]}}).encode('utf-8'); auth = base64.b64encode((os.environ['JIRA_USER'] + ':' + os.environ['JIRA_TOKEN']).encode('utf-8')).decode('ascii'); req = urllib.request.Request(url, data=payload, headers={'Authorization': 'Basic ' + auth, 'Content-Type': 'application/json'}, method='POST'); resp = urllib.request.urlopen(req, timeout=30); print('Jira status:', resp.status)"
                '''
            }
        }
    }
}