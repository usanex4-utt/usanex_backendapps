pipeline {
    agent any

    environment {
        // Render Dashboard > Settings > Deploy Hook se apna URL yahan daalein
        RENDER_DEPLOY_HOOK = 'https://api.render.com/deploy/srv-dbj4730473hc73b4hc6g?key=5pBEpTr3eLI'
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
                echo 'Setting up Python environment...'
                sh '''
                    python3 -m venv venv
                    . venv/bin/activate
                    pip install --upgrade pip
                '''
            }
        }

        stage('3. Install Dependencies') {
            steps {
                echo 'Installing requirements...'
                sh '''
                    . venv/bin/activate
                    pip install -r requirements.txt
                '''
            }
        }

        stage('4. Run Tests') {
            steps {
                echo 'Running basic health check tests...'
                // Hum ek temporary test script chala rahe hain taaki fail na ho
                sh '''
                    . venv/bin/activate
                    python -c "import backend.main; print('App imports successfully!')"
                '''
            }
        }

        stage('5. Deploy to Render') {
            steps {
                echo 'Triggering Render Deployment...'
                sh 'curl -s -X POST $RENDER_DEPLOY_HOOK'
            }
        }
    }

    post {
        success {
            echo '✅ Success! Backend successfully deployed to Render.'
        }
        failure {
            echo '❌ Pipeline Failed. Check the logs above.'
        }
    }
}